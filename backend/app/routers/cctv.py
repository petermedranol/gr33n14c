"""CCTV router — lightweight VMS over the recordings on the USB disk.

The Greeniac Raspberry Pi records each IP camera's RTSP stream into dated MP4
segments on the USB disk (systemd service ``cctv-<camera>``). This router lets the
frontend browse and play those recordings and fetch a live JPEG snapshot.

Recordings, detection events and bark events are indexed in PostgreSQL (see
``app.models.cctv``) so listing them is a fast DB query instead of scanning the
USB disk on every request. The recorder writes segments directly to disk, so a
periodic reconciler (``reconcile_recordings``) keeps the ``cctv_recordings`` table
in sync (new segments, web/backed-up flags, retention deletions). Events and barks
are inserted by the token-authed ingest endpoints.

Endpoints (prefix ``/api/cctv``, all require an authenticated user):
- GET /cameras                        → configured cameras
- GET /{camera}/days                  → dates that have recordings
- GET /{camera}/recordings?date=...   → segments for a given day
- GET /{camera}/file/{name}           → download the original H.265 segment (HTTP Range OK)
- GET /{camera}/play/{name}           → H.264 720p transcode of a recording (Chrome playback)
- GET /{camera}/live                  → smooth live H.264 720p video stream
- GET /{camera}/snapshot              → live JPEG grabbed from the camera
"""

import asyncio
import base64
import contextlib
import io
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlsplit, urlunsplit

import numpy as np
from fastapi import APIRouter, Body, Depends, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import onvif_ptz
from app.core.config import settings
from app.core.database import AsyncSessionLocal, get_db
from app.deps import get_current_user
from app.models.cctv import BarkEvent, DetectionEvent, EventFace, KnownFace, Recording

# Footage is sensitive: require a logged-in user for every endpoint.
router = APIRouter(
    prefix="/api/cctv",
    tags=["cctv"],
    dependencies=[Depends(get_current_user)],
)

# Separate router WITHOUT cookie auth: the PC detector pushes events here using a
# shared token (it can't do a browser login).
ingest_router = APIRouter(prefix="/api/cctv", tags=["cctv"])

# Detection-event filenames: garage_2026-11-17_20-05-01.jpg
_EVENT_RE = re.compile(
    r"^(?P<cam>[a-z0-9]+)_(?P<ts>\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.jpg$"
)

# Camera registry. Extend with more cameras as they are integrated.
CAMERAS: dict[str, dict] = {
    "garage": {"name": "Rasmus", "rtsp": settings.GARAGE_RTSP_URL},
    "patiopapas": {"name": "Patio Papás", "rtsp": settings.PATIOPAPAS_RTSP_URL},
    "pasillo": {"name": "Pasillo", "rtsp": settings.PASILLO_RTSP_URL},
    "cam1": {"name": "Patio Papás 2", "rtsp": settings.CAM1_RTSP_URL},
    "cam2": {"name": "Garage", "rtsp": settings.CAM2_RTSP_URL},
    # Nevería 321: cloud camera, recorded on the PC and pushed here. No live RTSP
    # (its cloud stream only passes through, can't be decoded for live) — recordings
    # only. The dashboard tab shows them (download + browser playback via web copies).
    "321": {"name": "Nevería", "rtsp": ""},
}

# Segment filenames look like: garage_2026-11-17_15-30-00.mp4
_SEG_RE = re.compile(
    r"^(?P<cam>[a-z0-9]+)_(?P<ts>\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.mp4$"
)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Only one live snapshot decode at a time (HEVC decode is CPU-heavy on the Pi).
_snapshot_lock = asyncio.Lock()
_SNAPSHOT_TIMEOUT = 20  # seconds

_TRANSCODE_CHUNK = 64 * 1024

# Protected media must never be cached by a CDN (Cloudflare) — otherwise a cached
# .jpg/.mp4 would be served to anyone, bypassing the session check.
_NO_CACHE = {"Cache-Control": "no-store, private"}
# Event/bark snapshots are immutable (a given filename always maps to the same image),
# so let the BROWSER cache them for a long time. "private" keeps them out of the shared
# CDN (no leaking across users) while killing the re-download of every thumbnail on each
# page load — the main cause of slow remote viewing over the Cloudflare tunnel.
_IMG_CACHE = {"Cache-Control": "private, max-age=31536000, immutable"}

# Image size caps. The detector pushes up to 4K annotated JPEGs over a small WiFi
# uplink to a weak Pi; the gallery shows the thumb at ~92px and the full at modest
# size. We resize ONCE on ingest (not on every serve) so the disk + bandwidth cost
# drops permanently. thumbnail() preserves aspect and never upscales.
_IMG_FULL_CAP = (1280, 720)   # "full" image capped at 720p
_IMG_THUMB_CAP = (150, 150)   # thumbnail ~150px (shown ~92px in the grid)


def save_image_variants(
    raw: bytes,
    full_path: str,
    thumb_path: str | None = None,
    full_cap: tuple[int, int] = _IMG_FULL_CAP,
    thumb_cap: tuple[int, int] = _IMG_THUMB_CAP,
) -> bool:
    """Write a size-capped ``full`` JPEG (and optionally a small ``thumb``) from
    raw upload bytes. Shared by detection events, bark snapshots and avatars.

    Returns True if a thumbnail was written. On any decode/encode error the raw
    bytes are written to ``full_path`` untouched (no thumb) so an event is never
    lost to a bad image.
    """
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im = ImageOps.exif_transpose(im)  # honour phone orientation
            im = im.convert("RGB")
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            full = im.copy()
            full.thumbnail(full_cap)
            full.save(full_path, "JPEG", quality=80)
            if thumb_path:
                os.makedirs(os.path.dirname(thumb_path), exist_ok=True)
                thumb = im.copy()
                thumb.thumbnail(thumb_cap)
                thumb.save(thumb_path, "JPEG", quality=70)
                return True
        return False
    except Exception:  # noqa: BLE001 — never lose the event over a resize failure
        try:
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, "wb") as fh:
                fh.write(raw)
        except OSError:
            pass
        return False


def _parse_seg_ts(ts: str) -> datetime:
    """Parse a ``YYYY-MM-DD_HH-MM-SS`` stamp into a naive datetime."""
    return datetime.strptime(ts, "%Y-%m-%d_%H-%M-%S")


def _camera_or_404(camera: str) -> dict:
    cam = CAMERAS.get(camera)
    if cam is None:
        raise HTTPException(status_code=404, detail="Cámara no encontrada.")
    return cam


def _camera_dir(camera: str) -> str:
    return os.path.join(settings.CCTV_ROOT, camera)


@router.get("/cameras", summary="List configured cameras")
def list_cameras():
    """Return the cameras known to the backend."""
    return [{"id": cid, "name": c["name"]} for cid, c in CAMERAS.items()]


@router.get("/{camera}/days", summary="Dates that have recordings")
async def list_days(camera: str, db: AsyncSession = Depends(get_db)):
    """Return the list of dates (YYYY-MM-DD) that have recordings, newest first.

    Pure DB query against the recordings index (kept in sync by the reconciler)."""
    _camera_or_404(camera)
    rows = await db.execute(
        select(func.distinct(func.date(Recording.start)))
        .where(Recording.camera == camera)
        .order_by(func.date(Recording.start).desc())
    )
    return [d.isoformat() for (d,) in rows.all() if d is not None]


def _r2_backed_up_set() -> set[str]:
    """Segment names already uploaded to R2. Read from the index file that the
    backup script (cctv_backup.sh) refreshes each run. Empty if unavailable."""
    idx = os.path.join(settings.CCTV_ROOT, ".r2_index.txt")
    try:
        with open(idx, encoding="utf-8") as fh:
            return {line.strip() for line in fh if line.strip()}
    except OSError:
        return set()


@router.get("/{camera}/recordings", summary="Segments for a given day")
async def list_recordings(
    camera: str,
    date: str = Query(..., description="YYYY-MM-DD"),
    db: AsyncSession = Depends(get_db),
):
    """Return the recorded segments for ``camera`` on ``date`` (DB query)."""
    _camera_or_404(camera)
    if not _DATE_RE.match(date):
        raise HTTPException(status_code=400, detail="Fecha inválida (use YYYY-MM-DD).")
    day = datetime.strptime(date, "%Y-%m-%d")
    rows = await db.execute(
        select(Recording)
        .where(
            Recording.camera == camera,
            Recording.start >= day,
            Recording.start < day + timedelta(days=1),
        )
        .order_by(Recording.start.asc())
    )
    return [
        {
            "name": r.name,
            "date": date,
            "start": r.start.isoformat(),
            "size": r.size,
            "backed_up": r.backed_up,
            "web_ready": r.web_ready,
        }
        for r in rows.scalars().all()
    ]


def _resolve_segment(camera: str, name: str) -> str:
    """Validate a segment filename and return its absolute path (prevents traversal)."""
    m = _SEG_RE.match(name)
    if not m or m.group("cam") != camera:
        raise HTTPException(status_code=400, detail="Nombre de archivo inválido.")
    base = os.path.normpath(_camera_dir(camera))
    path = os.path.normpath(os.path.join(base, name))
    if not path.startswith(base + os.sep):
        raise HTTPException(status_code=400, detail="Ruta inválida.")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Grabación no encontrada.")
    return path


@router.get("/{camera}/file/{name}", summary="Download the original recording")
def get_recording(camera: str, name: str):
    """Serve the original H.265 MP4 segment. ``FileResponse`` honours the Range
    header, so the browser can seek and downloads can resume. Use this for
    downloading; for in-browser playback use ``/play`` (H.264)."""
    _camera_or_404(camera)
    path = _resolve_segment(camera, name)
    return FileResponse(path, media_type="video/mp4", filename=name, headers=_NO_CACHE)


async def _stream_ffmpeg(args: tuple[str, ...]):
    """Run ffmpeg writing fragmented MP4 to stdout and yield it to the client.

    ffmpeg is killed when the client disconnects (the generator is closed), so we
    never leave an orphan transcode running."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *args,
        "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        while True:
            chunk = await proc.stdout.read(_TRANSCODE_CHUNK)
            if not chunk:
                break
            yield chunk
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        await proc.wait()


@router.get("/{camera}/play/{name}", summary="H.264 playback for the browser")
async def play_recording(camera: str, name: str):
    """Serve a recording for in-browser playback.

    Preferred path: the PC converts each closed segment to a web-friendly H.264
    copy (``web/<name>``). If that exists we serve it directly with ``FileResponse``
    (instant start + proper seeking, no Pi CPU). Until it's ready we fall back to an
    on-the-fly transcode on the Pi (slow for 4K H.265, but better than nothing)."""
    _camera_or_404(camera)
    src = _resolve_segment(camera, name)  # validates name, ensures original exists

    web_path = os.path.join(_camera_dir(camera), "web", name)
    if os.path.isfile(web_path):
        return FileResponse(web_path, media_type="video/mp4", headers=_NO_CACHE)

    return StreamingResponse(
        _stream_ffmpeg((
            "-i", src,
            "-map", "0:v:0", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "26", "-pix_fmt", "yuv420p", "-vf", "scale=-2:720", "-an",
        )),
        media_type="video/mp4",
        headers=_NO_CACHE,
    )


def _sub_stream_url(rtsp: str) -> str:
    """Build the low-res sub-stream RTSP URL from the main one.

    The main feed is 4K H.265, which the Pi 4 cannot software-decode in real time
    (gray/garbled live). The camera also serves a light D1/H.265 "extra" stream at
    ``/h264/ch1/sub/av_stream`` (≈800x448) — tiny to decode. We transcode THAT to
    H.264 for the browser, keeping the Pi comfortable."""
    parts = urlsplit(rtsp)
    return urlunsplit((parts.scheme, parts.netloc, "/h264/ch1/sub/av_stream", "", ""))


@router.get("/{camera}/live", summary="Smooth live H.264 video stream")
async def live_stream(camera: str):
    """Transcode the camera's live sub-stream to H.264 and stream it as a
    fragmented MP4, so the browser shows smooth live video instead of a stuttering
    sequence of JPEG snapshots. The transcode stops when the viewer leaves."""
    cam = _camera_or_404(camera)
    rtsp = cam["rtsp"]
    if not rtsp:
        raise HTTPException(status_code=503, detail="Cámara sin URL RTSP configurada.")
    sub = _sub_stream_url(rtsp)
    return StreamingResponse(
        _stream_ffmpeg((
            "-rtsp_transport", "tcp", "-fflags", "nobuffer", "-i", sub,
            "-map", "0:v:0", "-c:v", "libx264", "-preset", "ultrafast",
            "-tune", "zerolatency", "-g", "24", "-pix_fmt", "yuv420p", "-an",
        )),
        media_type="video/mp4",
        headers=_NO_CACHE,
    )


# Only these HLS filenames may be proxied (playlist + numbered segments).
_HLS_FILE_RE = re.compile(r"^(stream\.m3u8|seg_\d{5}\.ts)$")


@router.get("/{camera}/hls/{filename}", summary="Live HLS (proxied from the PC gateway)")
async def hls_proxy(camera: str, filename: str):
    """Relay the PC gateway's HLS playlist/segments to the browser.

    The PC (GPU) produces a smooth 720p H.264 HLS stream on the LAN; the browser
    never talks to it directly — it asks the backend (with the user's session) and
    we fetch from the gateway adding the shared token. HLS segments are small finite
    files, so this passes cleanly through Cloudflare (unlike an endless stream)."""
    _camera_or_404(camera)
    if not settings.GARAGE_HLS_GATEWAY:
        raise HTTPException(status_code=503, detail="Gateway de video en vivo no configurado.")
    if not _HLS_FILE_RE.match(filename):
        raise HTTPException(status_code=400, detail="Archivo HLS inválido.")

    url = f"{settings.GARAGE_HLS_GATEWAY.rstrip('/')}/{camera}/{filename}"

    def _fetch() -> bytes:
        req = urllib.request.Request(url, headers={"X-Gateway-Token": settings.GARAGE_HLS_TOKEN})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.read()

    try:
        data = await asyncio.to_thread(_fetch)
    except Exception:  # noqa: BLE001 — gateway down / unreachable
        raise HTTPException(status_code=502, detail="El gateway de video no respondió.")

    ctype = "application/vnd.apple.mpegurl" if filename.endswith(".m3u8") else "video/mp2t"
    # The playlist changes every second; if Cloudflare caches it, hls.js keeps
    # getting a stale segment list and the live view freezes. CDN-Cache-Control
    # tells Cloudflare's edge not to cache it (independent of browser caching).
    return Response(
        content=data,
        media_type=ctype,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "CDN-Cache-Control": "no-store",
            "Cloudflare-CDN-Cache-Control": "no-store",
        },
    )


@router.get("/{camera}/snapshot", summary="Live JPEG snapshot from the camera")
async def snapshot(camera: str):
    """Grab a single live frame from the camera and return it as JPEG.

    Uses the sub-stream (subtype=1) for a faster decode. The camera sends H.265,
    which ffmpeg decodes in software — fine for one frame, hence the lock/timeout.
    """
    cam = _camera_or_404(camera)
    rtsp = cam["rtsp"]
    if not rtsp:
        raise HTTPException(status_code=503, detail="Cámara sin URL RTSP configurada.")
    sub = rtsp.replace("subtype=0", "subtype=1")
    async with _snapshot_lock:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-rtsp_transport", "tcp", "-i", sub,
            "-frames:v", "1", "-vf", "scale=1280:-2", "-q:v", "4",
            "-f", "mjpeg", "pipe:1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=_SNAPSHOT_TIMEOUT
            )
        except asyncio.TimeoutError:
            proc.kill()
            raise HTTPException(status_code=504, detail="La cámara no respondió a tiempo.")
        if proc.returncode != 0 or not stdout:
            raise HTTPException(
                status_code=503,
                detail=f"No se pudo capturar imagen: {stderr.decode()[-300:]}",
            )
    return Response(
        content=stdout,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


# ---------------------------------------------------------------------------
# PTZ control (pan/tilt/zoom, presets, patrol) — Garage camera via ONVIF.
# The browser never talks to the camera directly: it calls these session-
# protected endpoints and the Pi relays the command over the LAN.
# ---------------------------------------------------------------------------

# Only the Garage camera is PTZ-capable / ONVIF-wired for now.
_PTZ_CAMERAS = {"garage"}


def _ptz_camera_or_404(camera: str) -> None:
    _camera_or_404(camera)
    if camera not in _PTZ_CAMERAS:
        raise HTTPException(status_code=400, detail="Esta cámara no soporta PTZ.")


class PtzMove(BaseModel):
    pan: float = Field(0.0, ge=-1.0, le=1.0)   # + derecha / - izquierda
    tilt: float = Field(0.0, ge=-1.0, le=1.0)  # + arriba / - abajo
    zoom: float = Field(0.0, ge=-1.0, le=1.0)  # + acercar / - alejar
    duration: float = Field(0.4, ge=0.1, le=1.5)  # step pulse length (seconds)


class PtzPreset(BaseModel):
    name: str = Field(..., min_length=1, max_length=32)


class PtzTour(BaseModel):
    action: str = Field(..., pattern="^(start|stop)$")
    dwell: int = Field(10, ge=3, le=120)  # seconds per preset


def _ptz_guard(fn):
    """Translate PTZError into a clean 502 for the client."""
    try:
        return fn()
    except onvif_ptz.PTZError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/{camera}/ptz/move", summary="Start a continuous PTZ move")
async def ptz_move(camera: str, body: PtzMove):
    """Begin moving (hold). The frontend calls this on mouse-down / touch-start
    and ``/ptz/stop`` on release."""
    _ptz_camera_or_404(camera)
    await asyncio.to_thread(
        lambda: _ptz_guard(lambda: onvif_ptz.move(body.pan, body.tilt, body.zoom))
    )
    return {"ok": True}


@router.post("/{camera}/ptz/stop", summary="Stop all PTZ motion")
async def ptz_stop(camera: str):
    _ptz_camera_or_404(camera)
    await asyncio.to_thread(lambda: _ptz_guard(onvif_ptz.stop))
    return {"ok": True}


@router.post("/{camera}/ptz/step", summary="Nudge the camera a small fixed step")
async def ptz_step(camera: str, body: PtzMove):
    """One tap = one small move then auto-stop. Controllable despite live latency."""
    _ptz_camera_or_404(camera)
    try:
        await onvif_ptz.step(body.pan, body.tilt, body.zoom, body.duration)
    except onvif_ptz.PTZError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"ok": True}


@router.get("/{camera}/ptz/presets", summary="List saved PTZ presets")
async def ptz_presets(camera: str):
    _ptz_camera_or_404(camera)
    presets = await asyncio.to_thread(lambda: _ptz_guard(onvif_ptz.list_presets))
    return {"presets": presets, "tour_active": onvif_ptz.tour_active()}


@router.post("/{camera}/ptz/goto/{token}", summary="Go to a saved preset")
async def ptz_goto(camera: str, token: str):
    _ptz_camera_or_404(camera)
    await asyncio.to_thread(lambda: _ptz_guard(lambda: onvif_ptz.goto_preset(token)))
    return {"ok": True}


@router.post("/{camera}/ptz/preset", summary="Save current position as a preset")
async def ptz_save_preset(camera: str, body: PtzPreset):
    _ptz_camera_or_404(camera)
    token = await asyncio.to_thread(
        lambda: _ptz_guard(lambda: onvif_ptz.save_preset(body.name))
    )
    return {"ok": True, "token": token}


@router.delete("/{camera}/ptz/preset/{token}", summary="Delete a saved preset")
async def ptz_delete_preset(camera: str, token: str):
    _ptz_camera_or_404(camera)
    await asyncio.to_thread(lambda: _ptz_guard(lambda: onvif_ptz.remove_preset(token)))
    return {"ok": True}


@router.post("/{camera}/ptz/tour", summary="Start/stop the preset patrol")
async def ptz_tour(camera: str, body: PtzTour):
    """Backend-driven patrol: cycle the saved presets, dwelling ``dwell`` seconds
    on each. Needs at least two presets to do anything visible."""
    _ptz_camera_or_404(camera)
    if body.action == "start":
        await onvif_ptz.start_tour(body.dwell)
    else:
        await onvif_ptz.stop_tour()
    return {"ok": True, "tour_active": onvif_ptz.tour_active()}


# ---------------------------------------------------------------------------
# Detection events (pushed by the PC detector, shown in the dashboard gallery)
# ---------------------------------------------------------------------------

def _events_dir() -> str:
    os.makedirs(settings.CCTV_EVENTS_DIR, exist_ok=True)
    return settings.CCTV_EVENTS_DIR


def _events_thumbs_dir() -> str:
    d = os.path.join(_events_dir(), "thumbs")
    os.makedirs(d, exist_ok=True)
    return d


def _parse_faces_field(faces_str: str) -> list[dict]:
    """Parse the 'faces' JSON form field into a list of {embedding, bbox} dicts.

    Returns [] on any error (bad base64, wrong shape, etc.) so a corrupt payload
    never loses the event.
    """
    if not faces_str:
        return []
    try:
        faces_data = json.loads(faces_str)
        if not isinstance(faces_data, list):
            return []
        result = []
        for item in faces_data:
            emb_b64 = item.get("embedding", "")
            bbox = item.get("bbox", [])
            if not emb_b64 or len(bbox) != 4:
                continue
            emb_bytes = base64.b64decode(emb_b64)
            if len(emb_bytes) != 2048:  # 512 float32
                continue
            result.append({"embedding": emb_bytes, "bbox": bbox})
        return result
    except Exception:  # noqa: BLE001
        return []


def _bbox_str(bbox: list) -> str:
    """Convert [x1, y1, x2, y2] to 'x1,y1,x2,y2' CSV string."""
    return ",".join(str(int(v)) for v in bbox)


@ingest_router.post("/events/ingest", summary="Receive a detection event from the detector")
async def ingest_event(
    image: UploadFile = File(...),
    camera: str = Form("garage"),
    ts: str = Form(...),
    count: int = Form(1),
    # Optional primary face embedding: base64 of 512 float32 (.tobytes() → 2048 bytes).
    embedding: str = Form(""),
    # Optional multi-face list (Phase 2): JSON string [{embedding (b64), bbox:[x1,y1,x2,y2]}, ...].
    faces: str = Form(""),
    x_ingest_token: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Store a detection photo (full 720p + 150px thumb) and index it in the DB.
    Authenticated with a shared token (the PC detector can't do a browser login).

    When the 'faces' field is present, inserts one EventFace row per detected face
    (ordered by size desc) for multi-face labelling (Phase 2).
    """
    if not settings.CCTV_INGEST_TOKEN or x_ingest_token != settings.CCTV_INGEST_TOKEN:
        raise HTTPException(status_code=401, detail="Token de ingesta inválido.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", ts):
        raise HTTPException(status_code=400, detail="ts inválido.")
    cam = re.sub(r"[^a-z0-9]", "", camera.lower()) or "garage"
    name = f"{cam}_{ts}.jpg"
    raw = await image.read()
    has_thumb = save_image_variants(
        raw,
        os.path.join(_events_dir(), name),
        os.path.join(_events_thumbs_dir(), name),
    )
    emb_bytes: bytes | None = None
    if embedding:
        try:
            emb_bytes = base64.b64decode(embedding)
        except Exception:  # noqa: BLE001 — bad base64 must not lose the event
            emb_bytes = None
    event = DetectionEvent(
        camera=cam, ts=ts, start=_parse_seg_ts(ts),
        count=count, file=name, has_thumb=has_thumb,
        embedding=emb_bytes,
    )
    db.add(event)
    await db.flush()  # populate event.id before inserting EventFace rows

    faces_parsed = _parse_faces_field(faces)
    for idx, face in enumerate(faces_parsed):
        db.add(EventFace(
            event_id=event.id,
            face_idx=idx,
            embedding=face["embedding"],
            bbox=_bbox_str(face["bbox"]),
        ))

    await db.commit()
    return {"ok": True, "file": name}


@ingest_router.post("/events/embedding", summary="Backfill an embedding for an existing event")
async def set_event_embedding(
    camera: str = Body(...),
    ts: str = Body(...),
    embedding: str = Body(...),
    faces: str = Body(""),
    x_ingest_token: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Find the detection event at (camera, ts) and store its face embedding.

    Used by backfill_embeddings.py to attach embeddings to events that were
    ingested before the PC side started sending them. body: JSON
    {camera, ts, embedding (base64 of 512 float32), faces (optional JSON string)}.

    When 'faces' is provided, existing EventFace rows for the event are replaced
    with the new list (Phase 2 backfill).
    """
    if not settings.CCTV_INGEST_TOKEN or x_ingest_token != settings.CCTV_INGEST_TOKEN:
        raise HTTPException(status_code=401, detail="Token de ingesta inválido.")
    try:
        emb_bytes = base64.b64decode(embedding)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="embedding base64 inválido.")
    cam = re.sub(r"[^a-z0-9]", "", camera.lower()) or "garage"
    row = await db.execute(
        select(DetectionEvent)
        .where(DetectionEvent.camera == cam, DetectionEvent.ts == ts)
        .limit(1)
    )
    event = row.scalars().first()
    if event is None:
        return {"ok": True, "matched": False}

    event.embedding = emb_bytes

    # Phase 2: replace EventFace rows when faces payload is present.
    faces_parsed = _parse_faces_field(faces)
    if faces_parsed:
        old_rows = await db.execute(
            select(EventFace).where(EventFace.event_id == event.id)
        )
        for old in old_rows.scalars().all():
            await db.delete(old)
        for idx, face in enumerate(faces_parsed):
            db.add(EventFace(
                event_id=event.id,
                face_idx=idx,
                embedding=face["embedding"],
                bbox=_bbox_str(face["bbox"]),
            ))

    await db.commit()
    return {"ok": True, "matched": True}


_SEGMENT_SECONDS = 600  # recording segments are 10 minutes


async def _clip_status_matcher(db: AsyncSession, cameras: set[str]):
    """Return ``match(camera, start) -> (web_ready, has_clip)`` for an event time:

    - ``has_clip``: a recording segment of that camera covers ``start`` — i.e. the
      clip still exists on disk (or did when last reconciled). False means the clip
      is gone (pruned by retention / recorded before the last wipe) and will never
      come, so the UI must NOT pretend it is "processing".
    - ``web_ready``: that covering segment has a browser-playable H.264 copy.

    One DB query over the cameras present in the result set (no disk access)."""
    if not cameras:
        return lambda camera, start: (False, False)
    rows = await db.execute(
        select(Recording.camera, Recording.start, Recording.web_ready)
        .where(Recording.camera.in_(cameras))
    )
    by_cam: dict[str, list[tuple[datetime, bool]]] = {}
    for cam, start, web_ready in rows.all():
        by_cam.setdefault(cam, []).append((start, web_ready))

    def match(camera: str, start: datetime) -> tuple[bool, bool]:
        for s, web_ready in by_cam.get(camera, ()):
            if s <= start < s + timedelta(seconds=_SEGMENT_SECONDS):
                return (web_ready, True)
        return (False, False)

    return match


@router.get("/events", summary="Recent detection events (newest first)")
async def list_events(
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """Return the most recent detection events for the dashboard gallery (DB query)."""
    rows = await db.execute(
        select(DetectionEvent).order_by(DetectionEvent.start.desc()).limit(limit)
    )
    events = rows.scalars().all()
    match = await _clip_status_matcher(db, {e.camera for e in events})
    out = []
    for e in events:
        web_ready, has_clip = match(e.camera, e.start)
        out.append({
            "id": e.id,
            "camera": e.camera,
            "ts": e.ts,
            "count": e.count,
            "file": e.file,
            "start": e.start.isoformat(),
            "web_ready": web_ready,
            "has_clip": has_clip,
            "person_name": e.person_name,
        })
    return out


# ---------------------------------------------------------------------------
# Face DB endpoint — the PC pulls known embeddings from the Pi.
# ---------------------------------------------------------------------------

@ingest_router.get("/faces/db", summary="Export all known face embeddings (for the PC detector)")
async def get_faces_db(
    x_ingest_token: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Return all rows from cctv_known_faces as base64 embeddings.

    The PC detector calls this on startup and periodically (TTL-based) to
    merge Pi-side known faces with its local NPZ database.
    """
    if not settings.CCTV_INGEST_TOKEN or x_ingest_token != settings.CCTV_INGEST_TOKEN:
        raise HTTPException(status_code=401, detail="Token de ingesta inválido.")
    rows = await db.execute(select(KnownFace))
    faces = [
        {
            "name": f.name,
            "embedding": base64.b64encode(f.embedding).decode(),
        }
        for f in rows.scalars().all()
    ]
    return {"faces": faces}


# ---------------------------------------------------------------------------
# Per-event face suggestion and label endpoints.
# ---------------------------------------------------------------------------

def _cosine_suggest(embedding_bytes: bytes, faces: list) -> dict | None:
    """Find the closest known face using cosine similarity (dot product of L2-normed vectors).

    Returns {"name": str, "score": float} or None if no faces are available.
    Runs synchronously — embeddings are small (512 floats), fast to compute.
    """
    if not faces:
        return None
    try:
        query = np.frombuffer(embedding_bytes, dtype=np.float32)  # (512,)
        norm = np.linalg.norm(query)
        if norm > 0:
            query = query / norm
        embeddings = np.stack([
            np.frombuffer(f.embedding, dtype=np.float32) for f in faces
        ])  # (N, 512)
        # Rows are already L2-normalised (stored that way from InsightFace).
        sims = embeddings @ query  # (N,)
        best_idx = int(np.argmax(sims))
        return {"name": faces[best_idx].name, "score": float(sims[best_idx])}
    except Exception:  # noqa: BLE001
        return None


@router.get("/events/{event_id}/suggest", summary="Suggest who appears in a detection event")
async def suggest_event_label(
    event_id: int,
    db: AsyncSession = Depends(get_db),
):
    """Compute a name suggestion for the event using cosine similarity against cctv_known_faces.

    Returns the best match (or null if the event has no embedding or there are no known faces)
    plus the list of unique known names for the label dropdown.
    """
    event = await db.get(DetectionEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Evento no encontrado.")

    rows = await db.execute(select(KnownFace))
    known = rows.scalars().all()

    # Sorted unique names for the dropdown, regardless of whether we have an embedding.
    people = sorted({f.name for f in known})

    suggestion = None
    if event.embedding and known:
        suggestion = _cosine_suggest(event.embedding, known)

    return {"suggestion": suggestion, "people": people}


class LabelBody(BaseModel):
    name: str


@router.post("/events/{event_id}/label", summary="Label a detection event with a person name")
async def label_event(
    event_id: int,
    body: LabelBody,
    db: AsyncSession = Depends(get_db),
):
    """Set the person_name on a detection event and optionally enroll the face embedding.

    If the event has an embedding, an entry is upserted into cctv_known_faces
    (keyed on source_event_id so re-labelling the same event doesn't add duplicates).
    Allows re-labelling: calling this again with a different name updates both the event
    and the known_face row.
    """
    name = body.name.strip()[:64]
    if not name:
        raise HTTPException(status_code=400, detail="El nombre no puede estar vacío.")

    event = await db.get(DetectionEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Evento no encontrado.")

    event.person_name = name

    if event.embedding:
        # Upsert by source_event_id: update the existing row if present, insert otherwise.
        existing = await db.execute(
            select(KnownFace).where(KnownFace.source_event_id == event_id).limit(1)
        )
        known = existing.scalars().first()
        if known is not None:
            known.name = name
            known.embedding = event.embedding
        else:
            db.add(KnownFace(
                name=name,
                embedding=event.embedding,
                source_event_id=event_id,
            ))

    await db.commit()
    return {"ok": True, "name": name}


@router.get("/events/{event_id}/faces", summary="List all faces in a detection event")
async def list_event_faces(
    event_id: int,
    db: AsyncSession = Depends(get_db),
):
    """Return the faces stored for a detection event, with per-face identity suggestions.

    Each face entry includes its bounding box, current label (if any), and the best
    cosine-similarity suggestion from cctv_known_faces.

    For events ingested before Phase 2 (no EventFace rows) but that have a primary
    embedding, a synthetic face_idx=0 entry is returned so the caller always gets a
    usable list.

    Response: {
        "faces": [{"face_idx", "bbox", "person_name", "suggestion"}],
        "people": [<unique known names>]
    }
    """
    event = await db.get(DetectionEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Evento no encontrado.")

    known_rows = await db.execute(select(KnownFace))
    known = known_rows.scalars().all()
    people = sorted({f.name for f in known})

    face_rows_result = await db.execute(
        select(EventFace)
        .where(EventFace.event_id == event_id)
        .order_by(EventFace.face_idx)
    )
    face_rows = face_rows_result.scalars().all()

    if face_rows:
        faces_out = []
        for ef in face_rows:
            suggestion = _cosine_suggest(ef.embedding, known) if known else None
            # Parse stored "x1,y1,x2,y2" back to list of ints.
            try:
                bbox = [int(v) for v in ef.bbox.split(",")]
            except Exception:  # noqa: BLE001
                bbox = []
            faces_out.append({
                "face_idx": ef.face_idx,
                "bbox": bbox,
                "person_name": ef.person_name,
                "suggestion": suggestion,
            })
    elif event.embedding:
        # Legacy event: synthesise a single face entry from the primary embedding.
        suggestion = _cosine_suggest(event.embedding, known) if known else None
        faces_out = [{
            "face_idx": 0,
            "bbox": [],  # no bbox for legacy events
            "person_name": event.person_name,
            "suggestion": suggestion,
        }]
    else:
        faces_out = []

    return {"faces": faces_out, "people": people}


class FaceLabelBody(BaseModel):
    name: str


@router.post("/events/{event_id}/faces/{face_idx}/label",
             summary="Label a specific face in a detection event")
async def label_event_face(
    event_id: int,
    face_idx: int,
    body: FaceLabelBody,
    db: AsyncSession = Depends(get_db),
):
    """Set the person_name for the face at (event_id, face_idx) and enroll it
    as a known face.

    If no EventFace row exists for that (event_id, face_idx), returns 404.
    After labelling, DetectionEvent.person_name is updated to a summary of all
    labelled faces in the event (comma-separated unique names) so the gallery
    badge stays current.

    Response: {"ok": True, "name": str, "summary": str}
    """
    name = body.name.strip()[:64]
    if not name:
        raise HTTPException(status_code=400, detail="El nombre no puede estar vacío.")

    # Fetch the specific face row.
    result = await db.execute(
        select(EventFace)
        .where(EventFace.event_id == event_id, EventFace.face_idx == face_idx)
        .limit(1)
    )
    ef = result.scalars().first()
    if ef is None:
        raise HTTPException(status_code=404, detail="Cara no encontrada en este evento.")

    ef.person_name = name

    # Upsert KnownFace: avoid duplicating the same face+name from the same event.
    # Key: (source_event_id, name) — allows the same event to contribute several
    # people (one known-face row per distinct name within the event).
    existing = await db.execute(
        select(KnownFace)
        .where(KnownFace.source_event_id == event_id, KnownFace.name == name)
        .limit(1)
    )
    known = existing.scalars().first()
    if known is not None:
        # Update the embedding (might be the best face of several with the same name).
        known.embedding = ef.embedding
    else:
        db.add(KnownFace(
            name=name,
            embedding=ef.embedding,
            source_event_id=event_id,
        ))

    # Rebuild the event-level person_name summary from all labelled faces.
    all_faces_result = await db.execute(
        select(EventFace)
        .where(EventFace.event_id == event_id)
        .order_by(EventFace.face_idx)
    )
    all_faces = all_faces_result.scalars().all()
    seen: list[str] = []
    seen_set: set[str] = set()
    for f in all_faces:
        if f.person_name and f.person_name not in seen_set:
            seen.append(f.person_name)
            seen_set.add(f.person_name)
    summary = ", ".join(seen)

    # Update the event summary badge.
    event = await db.get(DetectionEvent, event_id)
    if event is not None:
        event.person_name = summary or None

    await db.commit()
    return {"ok": True, "name": name, "summary": summary}


@router.delete("/events/{event_id}/faces/{face_idx}/label",
               summary="Remove the label from a specific face")
async def unlabel_event_face(
    event_id: int,
    face_idx: int,
    db: AsyncSession = Depends(get_db),
):
    """Clear the person_name of one face and drop its known-face enrollment — unless
    another face in the same event still carries that same name. Rebuilds the event
    summary badge afterwards."""
    result = await db.execute(
        select(EventFace)
        .where(EventFace.event_id == event_id, EventFace.face_idx == face_idx)
        .limit(1)
    )
    ef = result.scalars().first()
    if ef is None:
        raise HTTPException(status_code=404, detail="Cara no encontrada en este evento.")

    old_name = ef.person_name
    ef.person_name = None

    if old_name:
        # Keep the enrollment only if another face of this event still uses the name.
        others = await db.execute(
            select(EventFace).where(
                EventFace.event_id == event_id,
                EventFace.face_idx != face_idx,
                EventFace.person_name == old_name,
            ).limit(1)
        )
        if others.scalars().first() is None:
            dup = await db.execute(
                select(KnownFace).where(
                    KnownFace.source_event_id == event_id,
                    KnownFace.name == old_name,
                )
            )
            for k in dup.scalars().all():
                await db.delete(k)

    # Rebuild the event-level summary from the faces that remain labelled.
    all_faces = (await db.execute(
        select(EventFace).where(EventFace.event_id == event_id).order_by(EventFace.face_idx)
    )).scalars().all()
    seen: list[str] = []
    seen_set: set[str] = set()
    for f in all_faces:
        if f.person_name and f.person_name not in seen_set:
            seen.append(f.person_name)
            seen_set.add(f.person_name)
    summary = ", ".join(seen)
    event = await db.get(DetectionEvent, event_id)
    if event is not None:
        event.person_name = summary or None

    await db.commit()
    return {"ok": True, "summary": summary}


@router.delete("/events/{event_id}/label", summary="Remove the manual/event-level label")
async def unlabel_event(
    event_id: int,
    db: AsyncSession = Depends(get_db),
):
    """Clear an event's person_name (used for events with no detected faces) and drop
    any known-face enrollment created from this event that no labelled face still needs."""
    event = await db.get(DetectionEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Evento no encontrado.")

    event.person_name = None

    # Names still used by labelled faces of this event keep their enrollment.
    kept = await db.execute(
        select(EventFace.person_name).where(
            EventFace.event_id == event_id, EventFace.person_name.isnot(None)
        )
    )
    kept_names = {n for (n,) in kept.all() if n}

    dup = await db.execute(select(KnownFace).where(KnownFace.source_event_id == event_id))
    for k in dup.scalars().all():
        if k.name not in kept_names:
            await db.delete(k)

    await db.commit()
    return {"ok": True}


@router.get("/events/img/{name}", summary="A detection event image")
def get_event_image(name: str, thumb: bool = Query(False, description="Serve a small thumbnail")):
    if not _EVENT_RE.match(name):
        raise HTTPException(status_code=400, detail="Nombre inválido.")
    base = os.path.normpath(_events_dir())
    # Thumbs are generated at ingest and live in events/thumbs/<name>.
    if thumb:
        tpath = os.path.normpath(os.path.join(base, "thumbs", name))
        if tpath.startswith(base + os.sep) and os.path.isfile(tpath):
            return FileResponse(tpath, media_type="image/jpeg", headers=_IMG_CACHE)
    path = os.path.normpath(os.path.join(base, name))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Evento no encontrado.")
    return FileResponse(path, media_type="image/jpeg", headers=_IMG_CACHE)


# ---------------------------------------------------------------------------
# Bark detection events (audio) — pushed by the PC bark detector (bark.py).
# For calibration: the dashboard shows each bark's score + audio clip + snapshot
# so you can listen, validate, and tune the alert threshold.
# ---------------------------------------------------------------------------

_BARK_CFG = "bark_config.json"
_BARK_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")
_BARK_FILE_RE = re.compile(r"^bark_(?:[a-z0-9]+_)?\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.(wav|jpg)$")


def _bark_dir() -> str:
    d = os.path.join(settings.CCTV_EVENTS_DIR, "bark")
    os.makedirs(d, exist_ok=True)
    return d


def _bark_thumbs_dir() -> str:
    d = os.path.join(_bark_dir(), "thumbs")
    os.makedirs(d, exist_ok=True)
    return d


class BarkThreshold(BaseModel):
    threshold: float = Field(..., ge=0.05, le=0.95)


@ingest_router.post("/bark/ingest", summary="Receive a bark event from the detector")
async def ingest_bark(
    ts: str = Form(...),
    score: float = Form(...),
    person: int = Form(0),
    camera: str = Form("garage"),
    kind: str = Form("bark"),
    audio: UploadFile = File(...),
    image: UploadFile | None = File(None),
    x_ingest_token: str = Header(default=""),
    db: AsyncSession = Depends(get_db),
):
    if not settings.CCTV_INGEST_TOKEN or x_ingest_token != settings.CCTV_INGEST_TOKEN:
        raise HTTPException(status_code=401, detail="Token de ingesta inválido.")
    if not _BARK_TS_RE.match(ts):
        raise HTTPException(status_code=400, detail="ts inválido.")
    cam = re.sub(r"[^a-z0-9]", "", camera.lower()) or "garage"
    kind = re.sub(r"[^a-z]", "", kind.lower())[:16] or "bark"
    d = _bark_dir()
    wav_name = f"bark_{cam}_{ts}.wav"
    with open(os.path.join(d, wav_name), "wb") as fh:
        fh.write(await audio.read())
    img_name = ""
    has_thumb = False
    if image is not None:
        img_name = f"bark_{cam}_{ts}.jpg"
        has_thumb = save_image_variants(
            await image.read(),
            os.path.join(d, img_name),
            os.path.join(_bark_thumbs_dir(), img_name),
        )
    db.add(BarkEvent(
        camera=cam, ts=ts, start=_parse_seg_ts(ts), kind=kind,
        score=round(float(score), 3), person=int(person),
        file=wav_name, img=img_name, has_thumb=has_thumb,
    ))
    await db.commit()
    return {"ok": True}


@router.get("/bark/events", summary="Recent bark events (newest first)")
async def list_bark_events(
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    rows = await db.execute(
        select(BarkEvent).order_by(BarkEvent.start.desc()).limit(limit)
    )
    barks = rows.scalars().all()
    match = await _clip_status_matcher(db, {b.camera for b in barks})
    out = []
    for b in barks:
        web_ready, has_clip = match(b.camera, b.start)
        out.append({
            "camera": b.camera,
            "ts": b.ts,
            "kind": b.kind,
            "score": b.score,
            "person": b.person,
            "file": b.file,
            "img": b.img,
            "start": b.start.isoformat(),
            "web_ready": web_ready,
            "has_clip": has_clip,
        })
    return out


@router.get("/bark/clip/{name}", summary="A bark audio clip (WAV)")
def get_bark_clip(name: str):
    if not _BARK_FILE_RE.match(name) or not name.endswith(".wav"):
        raise HTTPException(status_code=400, detail="Nombre inválido.")
    base = os.path.normpath(_bark_dir())
    path = os.path.normpath(os.path.join(base, name))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Clip no encontrado.")
    return FileResponse(path, media_type="audio/wav", headers=_NO_CACHE)


@router.get("/bark/img/{name}", summary="A bark event snapshot")
def get_bark_img(name: str, thumb: bool = Query(False, description="Serve a small thumbnail")):
    if not _BARK_FILE_RE.match(name) or not name.endswith(".jpg"):
        raise HTTPException(status_code=400, detail="Nombre inválido.")
    base = os.path.normpath(_bark_dir())
    # Thumbs are generated at ingest and live in bark/thumbs/<name>.
    if thumb:
        tpath = os.path.normpath(os.path.join(base, "thumbs", name))
        if tpath.startswith(base + os.sep) and os.path.isfile(tpath):
            return FileResponse(tpath, media_type="image/jpeg", headers=_IMG_CACHE)
    path = os.path.normpath(os.path.join(base, name))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Imagen no encontrada.")
    return FileResponse(path, media_type="image/jpeg", headers=_IMG_CACHE)


@router.get("/bark/threshold", summary="Get the bark alert threshold")
def get_bark_threshold():
    path = os.path.join(_bark_dir(), _BARK_CFG)
    try:
        with open(path, encoding="utf-8") as fh:
            return {"threshold": float(json.load(fh).get("threshold", 0.3))}
    except (OSError, ValueError):
        return {"threshold": 0.3}


@router.post("/bark/threshold", summary="Set the bark alert threshold")
def set_bark_threshold(body: BarkThreshold):
    path = os.path.join(_bark_dir(), _BARK_CFG)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"threshold": round(body.threshold, 3)}, fh)
    return {"ok": True, "threshold": round(body.threshold, 3)}


# ---------------------------------------------------------------------------
# Recordings reconciler — keeps the cctv_recordings index in sync with disk.
#
# The recorder (systemd cctv-<cam>) writes MP4 segments directly to the USB disk
# and NEVER notifies the backend; web/<name> copies appear later (PC transcoder)
# and backed_up flips later (rclone → .r2_index.txt); retention prunes old files.
# A single periodic task reconciles all of that, so the listing endpoints are pure
# DB queries and never touch the disk per request.
# ---------------------------------------------------------------------------

RECONCILE_INTERVAL = 60  # seconds between reconcile passes


def _scan_camera_dir(camera: str, backed: set[str]) -> dict[str, dict]:
    """Scan one camera's recordings dir (blocking — run in a thread).

    Returns ``{name: {start, size, web_ready, backed_up}}``. Raises OSError if the
    directory is unreadable (e.g. USB unmounted) so the caller can skip that camera
    without wiping its rows."""
    base = _camera_dir(camera)
    web_names: set[str] = set()
    try:
        with os.scandir(os.path.join(base, "web")) as it:
            web_names = {e.name for e in it if e.is_file()}
    except OSError:
        pass  # no web/ dir yet is fine; a missing base dir raises below instead
    desired: dict[str, dict] = {}
    with os.scandir(base) as it:  # os.scandir caches stat → one syscall per entry
        for entry in it:
            m = _SEG_RE.match(entry.name)
            if not m or m.group("cam") != camera:
                continue
            try:
                size = entry.stat().st_size
            except OSError:
                continue
            desired[entry.name] = {
                "start": _parse_seg_ts(m.group("ts")),
                "size": size,
                "web_ready": entry.name in web_names,
                "backed_up": entry.name in backed,
            }
    return desired


async def _reconcile_once() -> None:
    """One reconcile pass over every camera: insert new segments, update changed
    size/web_ready/backed_up, delete rows whose file is gone."""
    backed = await asyncio.to_thread(_r2_backed_up_set)
    for camera in CAMERAS:
        try:
            desired = await asyncio.to_thread(_scan_camera_dir, camera, backed)
        except OSError:
            # Dir unreadable (USB unmounted / transient glitch): skip this camera
            # WITHOUT deleting its rows, so the index survives a mount hiccup.
            continue
        async with AsyncSessionLocal() as db:
            rows = await db.execute(select(Recording).where(Recording.camera == camera))
            existing = {r.name: r for r in rows.scalars().all()}
            for name, d in desired.items():
                r = existing.get(name)
                if r is None:
                    db.add(Recording(
                        camera=camera, name=name, start=d["start"], size=d["size"],
                        web_ready=d["web_ready"], backed_up=d["backed_up"],
                    ))
                elif (r.size != d["size"] or r.web_ready != d["web_ready"]
                      or r.backed_up != d["backed_up"]):
                    r.size, r.web_ready, r.backed_up = d["size"], d["web_ready"], d["backed_up"]
            for name, r in existing.items():
                if name not in desired:
                    await db.delete(r)
            await db.commit()


async def reconcile_recordings() -> None:
    """Background loop: reconcile the recordings index every RECONCILE_INTERVAL."""
    while True:
        try:
            await _reconcile_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — never let one bad pass kill the task
            pass
        await asyncio.sleep(RECONCILE_INTERVAL)


# ---------------------------------------------------------------------------
# Camera stream watchdog: alert (Telegram) when a camera stops recording.
#
# Signal = freshness of the newest recorded segment on disk. Locally-recorded
# cameras (the Pi pulls their RTSP) write their current segment continuously, so
# a dead stream freezes the newest file's mtime within seconds. Cameras pushed
# from the PC in ~10-min batches (Nevería 321) get a longer threshold so a normal
# batch gap is not mistaken for an outage.
#
# A power cut at the camera site kills the stream → no new segments → alert. This
# is exactly what was missing the day the Nevería lost power.
# ---------------------------------------------------------------------------


def _newest_segment_mtime(camera: str) -> float | None:
    """mtime (epoch seconds) of the newest .mp4 segment for a camera, or None if
    the folder has no segments or is unreadable."""
    base = os.path.join(settings.CCTV_ROOT, camera)
    newest: float | None = None
    try:
        with os.scandir(base) as it:
            for entry in it:
                m = _SEG_RE.match(entry.name)
                if not m or m.group("cam") != camera:
                    continue
                try:
                    mt = entry.stat().st_mtime
                except OSError:
                    continue
                if newest is None or mt > newest:
                    newest = mt
    except OSError:
        return None
    return newest


def _camwatch_threshold(camera: str) -> int:
    """Pushed cameras (no local RTSP) need a longer threshold than live ones."""
    pushed = not CAMERAS.get(camera, {}).get("rtsp")
    return (settings.CAMWATCH_STALE_SECONDS_PUSHED if pushed
            else settings.CAMWATCH_STALE_SECONDS)


def _human_age(seconds: float) -> str:
    """Human-readable duration, e.g. 64200s → '17 h 50 min', 300s → '5 min'."""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts = []
    if days:
        parts.append(f"{days} d")
    if hours:
        parts.append(f"{hours} h")
    if mins or not parts:
        parts.append(f"{mins} min")
    return " ".join(parts)


def _send_telegram(text: str) -> None:
    """Fire-and-forget Telegram alert to every configured chat that is armed
    (TELEGRAM_CHAT_ID may list several, comma/space separated — e.g. you + the Nevería
    owners; each chat arms/disarms independently). Uses stdlib urllib so the backend
    needs no extra dependency; call via asyncio.to_thread. A failure for one chat must
    never block the others or propagate."""
    token = settings.TELEGRAM_TOKEN
    chats = [c.strip() for c in re.split(r"[,\s]+", settings.TELEGRAM_CHAT_ID) if c.strip()]
    if not token or not chats:
        return
    for chat in chats:
        if not _is_armed(chat):
            continue
        data = urlencode({"chat_id": chat, "text": text}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        try:
            with urllib.request.urlopen(req, timeout=20):
                pass
        except Exception:  # noqa: BLE001 — one bad chat must not stop the rest
            continue


async def camera_watchdog() -> None:
    """Background loop: alert when a camera stops producing fresh recordings.

    Debounced (CAMWATCH_DEBOUNCE consecutive readings before flipping state) and
    given a startup grace period so a backend restart during normal operation does
    not false-alarm — but a camera that is STILL stale after the grace period IS
    reported, so a restart mid-outage is not silently swallowed."""
    if not settings.TELEGRAM_TOKEN or not settings.TELEGRAM_CHAT_ID:
        return  # alerts not configured → don't run the loop at all

    # Which cameras to watch: CAMWATCH_CAMERAS (comma/space separated) filtered to
    # the known registry; empty setting = all cameras. Default is just "321".
    _requested = [c.strip() for c in re.split(r"[,\s]+", settings.CAMWATCH_CAMERAS) if c.strip()]
    watched = [c for c in _requested if c in CAMERAS] if _requested else list(CAMERAS)
    if not watched:
        return  # nothing valid to watch → don't run

    await asyncio.sleep(60)  # let recorders + the first reconcile settle

    state: dict[str, dict] = {
        cam: {"down": False, "down_n": 0, "up_n": 0, "last_alert": 0.0}
        for cam in watched
    }
    debounce = max(1, settings.CAMWATCH_DEBOUNCE)
    remind = settings.CAMWATCH_REMIND_SECONDS

    while True:
        try:
            now = time.time()
            for cam in watched:
                mt = await asyncio.to_thread(_newest_segment_mtime, cam)
                if mt is None:
                    continue  # never recorded / folder gone → can't judge; skip
                age = now - mt
                threshold = _camwatch_threshold(cam)
                s = state[cam]
                name = CAMERAS[cam]["name"]

                if age > threshold:
                    s["down_n"], s["up_n"] = s["down_n"] + 1, 0
                    if not s["down"] and s["down_n"] >= debounce:
                        s["down"], s["last_alert"] = True, now
                        _send_telegram(
                            f"🔴 Cámara «{name}» SIN SEÑAL\n"
                            f"No se graba desde hace ~{_human_age(age)}. "
                            f"Posible corte de luz o caída de red en el sitio.\n"
                            f"— 321Bot"
                        )
                    elif s["down"] and remind and (now - s["last_alert"]) >= remind:
                        s["last_alert"] = now
                        _send_telegram(
                            f"🔴 Cámara «{name}» SIGUE sin señal (~{_human_age(age)} sin grabar).\n"
                            f"— 321Bot"
                        )
                else:
                    s["up_n"], s["down_n"] = s["up_n"] + 1, 0
                    if s["down"] and s["up_n"] >= debounce:
                        s["down"] = False
                        _send_telegram(
                            f"🟢 Cámara «{name}» de vuelta — grabando normal otra vez.\n"
                            f"— 321Bot"
                        )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — never let one bad pass kill the task
            pass
        await asyncio.sleep(max(5, settings.CAMWATCH_INTERVAL))


# ---------------------------------------------------------------------------
# 321Bot command listener: /armar /desarmar /estado over Telegram, so the camera
# alerts can be silenced (e.g. planned power work at the Nevería) without touching
# the Pi. The armed flag is persisted so it survives a backend restart and is
# shared with camera_watchdog above.
# ---------------------------------------------------------------------------


def _camwatch_state_path() -> str:
    return settings.CAMWATCH_STATE_FILE or os.path.join(os.getcwd(), "camwatch_state.json")


def _camwatch_load() -> dict:
    try:
        with open(_camwatch_state_path()) as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001 — missing/corrupt file → defaults
        return {}


def _camwatch_save(data: dict) -> None:
    try:
        with open(_camwatch_state_path(), "w") as fh:
            json.dump(data, fh)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# PC heartbeat helpers — persist the last heartbeat received from the PC so
# pc_watchdog can detect when the PC disappears between restarts.
# ---------------------------------------------------------------------------

def _pc_hb_path() -> str:
    return settings.PCWATCH_STATE_FILE or os.path.join(os.getcwd(), "pc_heartbeat.json")


def _pc_hb_load() -> dict:
    try:
        with open(_pc_hb_path()) as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001 — missing/corrupt file → defaults
        return {}


def _pc_hb_save(data: dict) -> None:
    try:
        with open(_pc_hb_path(), "w") as fh:
            json.dump(data, fh)
    except Exception:  # noqa: BLE001
        pass


@ingest_router.post("/pc/heartbeat", summary="Receive a liveness heartbeat from the PC")
async def ingest_pc_heartbeat(
    payload: dict = Body(default={}),
    x_ingest_token: str = Header(default=""),
):
    """Store the latest PC heartbeat (timestamp + per-detector log freshness ages).
    Authenticated with the same shared token used by the event ingest endpoint."""
    if not settings.CCTV_INGEST_TOKEN or x_ingest_token != settings.CCTV_INGEST_TOKEN:
        raise HTTPException(status_code=401, detail="Token de ingesta inválido.")
    _pc_hb_save({"ts": time.time(), "detectors": payload.get("detectors", {})})
    return {"ok": True}


# ---------------------------------------------------------------------------
# PC watchdog decision logic (pure function — testable without network/Telegram)
# ---------------------------------------------------------------------------

def _pc_alert_decision(
    hb: dict,
    now: float,
    stale: int,
    det_stale: int,
    detectors: list[str],
) -> dict:
    """Compute the current alert state from a heartbeat snapshot.

    Returns a dict with:
      ``pc_down``  — True if the heartbeat is older than ``stale`` seconds.
      ``pc_age``   — seconds since the last heartbeat (or 0 if no ts yet).
      ``detectors`` — {key: {"down": bool, "age": float|None}} for each detector.
                      age is None when the detector did not report its freshness.
    """
    ts = hb.get("ts")
    pc_age = (now - ts) if ts else 0.0
    pc_down = bool(ts) and pc_age > stale

    det_result: dict[str, dict] = {}
    for d in detectors:
        raw = hb.get("detectors", {}).get(d)
        if raw is None:
            det_result[d] = {"down": False, "age": None}
        else:
            age = float(raw)
            det_result[d] = {"down": age > det_stale, "age": age}

    return {"pc_down": pc_down, "pc_age": pc_age, "detectors": det_result}


# ---------------------------------------------------------------------------
# PC watchdog — sends Telegram alerts when the PC goes dark or a detector
# stops analysing (log stops updating). Mirrors camera_watchdog in structure.
# ---------------------------------------------------------------------------

_PC_LABEL_FALLBACK = {"garage": "Garage", "patiopapas": "Patio Papás"}


# Healthy checks in a row before a detector counts as recovered: a camera with a weak
# signal comes and goes, and each flap would otherwise send a red and a green message.
_DET_STABLE_CHECKS = 10


def _send_house_telegram(text: str) -> None:
    """Alert about the house PC/detectors through its own bot (the camera bot is shared
    with the owners of another place)."""
    token, chats = settings.HOUSE_TELEGRAM_TOKEN, settings.HOUSE_TELEGRAM_CHAT_ID
    if not token or not chats:
        _send_telegram(text)
        return
    for chat in (c for c in re.split(r"[,\s]+", chats) if c):
        data = urlencode({"chat_id": chat, "text": text}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        try:
            urllib.request.urlopen(req, timeout=15).close()
        except Exception:  # noqa: BLE001 — an alert failure must not kill the watchdog
            pass


async def pc_watchdog() -> None:
    """Background loop: alert when the PC heartbeat goes stale or a detector freezes.

    The PC sends a heartbeat every ~60 s carrying the mtime age of each detector's
    log. If the heartbeat itself stops arriving the PC is down; if a detector's log
    age grows past the threshold that specific detector is frozen while the PC is up.

    Debounced (PCWATCH_DEBOUNCE consecutive reads) and given a startup grace period."""
    if not ((settings.HOUSE_TELEGRAM_TOKEN and settings.HOUSE_TELEGRAM_CHAT_ID)
            or (settings.TELEGRAM_TOKEN and settings.TELEGRAM_CHAT_ID)):
        return  # alerts not configured → don't run the loop at all

    await asyncio.sleep(60)  # let the backend settle before the first check

    debounce = max(1, settings.PCWATCH_DEBOUNCE)
    remind = settings.PCWATCH_REMIND_SECONDS

    # Per-entity state dicts: PC-level + one per configured detector.
    pc_state: dict = {"down": False, "down_n": 0, "up_n": 0, "last_alert": 0.0}
    _det_keys = [d for d in re.split(r"[,\s]+", settings.PCWATCH_DETECTORS) if d.strip()]
    det_state: dict[str, dict] = {
        d: {"down": False, "down_n": 0, "up_n": 0, "last_alert": 0.0}
        for d in _det_keys
    }

    while True:
        try:
            now = time.time()
            hb = _pc_hb_load()

            if not hb.get("ts"):
                # No heartbeat ever received — do not false-alarm on a fresh install.
                await asyncio.sleep(max(5, settings.PCWATCH_INTERVAL))
                continue

            decision = _pc_alert_decision(
                hb, now,
                settings.PCWATCH_STALE_SECONDS,
                settings.PCWATCH_DETECTOR_STALE_SECONDS,
                _det_keys,
            )
            pc_down = decision["pc_down"]
            pc_age = decision["pc_age"]

            # ── PC-level (heartbeat) ──────────────────────────────────────
            if pc_down:
                pc_state["down_n"], pc_state["up_n"] = pc_state["down_n"] + 1, 0
                if not pc_state["down"] and pc_state["down_n"] >= debounce:
                    pc_state["down"], pc_state["last_alert"] = True, now
                    await asyncio.to_thread(
                        _send_house_telegram,
                        f"🔴 PC principal caída — sin detección de personas "
                        f"(~{_human_age(pc_age)} sin latido).\n"
                        f"Revisa que la PC esté encendida y con red.",
                    )
                elif pc_state["down"] and remind and (now - pc_state["last_alert"]) >= remind:
                    pc_state["last_alert"] = now
                    await asyncio.to_thread(
                        _send_house_telegram,
                        f"🔴 La PC principal SIGUE caída (~{_human_age(pc_age)} sin latido).",
                    )
            else:
                pc_state["up_n"], pc_state["down_n"] = pc_state["up_n"] + 1, 0
                if pc_state["down"] and pc_state["up_n"] >= debounce:
                    pc_state["down"] = False
                    await asyncio.to_thread(
                        _send_house_telegram,
                        "🟢 PC principal de vuelta — detección operando otra vez.",
                    )
                    # Reset per-detector down state without sending 🟢 per detector:
                    # after a full PC outage the detectors were trivially "down" too;
                    # emitting one 🟢 per detector right after the PC-recovery message
                    # would flood the chat. We clear the counts silently so the next
                    # real per-detector anomaly is detected fresh.
                    for ds in det_state.values():
                        ds["down"] = False
                        ds["down_n"] = 0
                        ds["up_n"] = 0

            # ── Per-detector (log freshness) ──────────────────────────────
            # Only meaningful while the PC heartbeat itself is fresh.
            if not pc_down and _det_keys:
                for d, ds in det_state.items():
                    info = decision["detectors"].get(d, {})
                    det_age = info.get("age")
                    if det_age is None:
                        continue  # detector not reporting freshness → can't judge; skip
                    label = CAMERAS.get(d, {}).get("name") or _PC_LABEL_FALLBACK.get(d, d)
                    if info["down"]:
                        ds["down_n"], ds["up_n"] = ds["down_n"] + 1, 0
                        if not ds["down"] and ds["down_n"] >= debounce:
                            ds["down"], ds["last_alert"] = True, now
                            await asyncio.to_thread(
                                _send_house_telegram,
                                f"🔴 Detector «{label}» congelado/caído "
                                f"(~{_human_age(det_age)} sin analizar).",
                            )
                        elif ds["down"] and remind and (now - ds["last_alert"]) >= remind:
                            ds["last_alert"] = now
                            await asyncio.to_thread(
                                _send_house_telegram,
                                f"🔴 Detector «{label}» SIGUE congelado/caído "
                                f"(~{_human_age(det_age)} sin analizar).",
                            )
                    else:
                        ds["up_n"], ds["down_n"] = ds["up_n"] + 1, 0
                        if ds["down"] and ds["up_n"] >= max(debounce, _DET_STABLE_CHECKS):
                            ds["down"] = False
                            await asyncio.to_thread(
                                _send_house_telegram,
                                f"🟢 Detector «{label}» analizando otra vez.",
                            )

        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — never let one bad pass kill the task
            pass
        await asyncio.sleep(max(5, settings.PCWATCH_INTERVAL))


def _is_armed(chat_id: str) -> bool:
    """Per-chat switch: alerts are on by default; «desarmar» silences only that chat."""
    return bool(_camwatch_load().get("armed_chats", {}).get(str(chat_id), True))


def _set_armed(chat_id: str, armed: bool) -> None:
    d = _camwatch_load()
    d.setdefault("armed_chats", {})[str(chat_id)] = armed
    _camwatch_save(d)


def _camwatch_watched() -> list[str]:
    req = [c.strip() for c in re.split(r"[,\s]+", settings.CAMWATCH_CAMERAS) if c.strip()]
    return [c for c in req if c in CAMERAS] if req else list(CAMERAS)


def _send_telegram_to(chat_id: str, text: str) -> None:
    """Reply to a single chat (command responses). Broadcast uses _send_telegram."""
    token = settings.TELEGRAM_TOKEN
    if not token:
        return
    data = urlencode({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    try:
        with urllib.request.urlopen(req, timeout=20):
            pass
    except Exception:  # noqa: BLE001
        pass


_CAMBOT_HELP = (
    "🤖 321Bot — alertas de la cámara de la Nevería\n"
    "(puedes escribir con o sin «/»)\n"
    "estado — ¿alertas activas? y antigüedad de la última grabación\n"
    "armar — activar alertas\n"
    "desarmar — silenciar alertas (no aviso si se cae)\n"
    "ayuda — esta ayuda"
)


def _cambot_status_text(chat_id: str) -> str:
    lines = ["🟢 Alertas ACTIVAS (este chat)" if _is_armed(chat_id)
             else "🔕 Alertas SILENCIADAS (este chat)"]
    now = time.time()
    for cam in _camwatch_watched():
        name = CAMERAS[cam]["name"]
        mt = _newest_segment_mtime(cam)
        if mt is None:
            lines.append(f"• {name}: sin grabaciones")
        else:
            ok = (now - mt) <= _camwatch_threshold(cam)
            lines.append(f"• {name}: última grabación hace {_human_age(now - mt)} "
                         + ("✅" if ok else "⚠️ sin señal"))
    return "\n".join(lines)


def _cambot_handle(text: str, chat_id: str) -> None:
    t = text.strip()
    if not t:
        return
    # Tolerant: accept with or without a leading "/", and common word variants.
    word = t.lstrip("/").split()[0].lower().split("@")[0]
    if word in ("armar", "armado", "arma", "activar", "activa", "activado", "encender", "on"):
        _set_armed(chat_id, True)
        _send_telegram_to(chat_id, "🟢 Alertas de cámara ACTIVADAS para este chat.\n"
                                   "(No afecta a los demás.)\n— 321Bot\n\n"
                                   + _cambot_status_text(chat_id))
    elif word in ("desarmar", "desarmado", "desarma", "silenciar", "silencio", "apagar",
                  "pausar", "off"):
        _set_armed(chat_id, False)
        _send_telegram_to(chat_id, "🔕 Alertas de cámara SILENCIADAS para este chat. No te "
                                   "avisaré si la Nevería se cae hasta que mandes «armar». "
                                   "Los demás siguen recibiéndolas.\n— 321Bot")
    elif word in ("estado", "status", "estatus"):
        _send_telegram_to(chat_id, _cambot_status_text(chat_id))
    elif word in ("ayuda", "help", "start", "comandos", "menu", "menú"):
        _send_telegram_to(chat_id, _CAMBOT_HELP)
    else:
        _send_telegram_to(chat_id, "No entendí. Comandos:\n\n" + _CAMBOT_HELP)


def _cambot_get_updates(offset: int | None) -> dict:
    token = settings.TELEGRAM_TOKEN
    params: dict = {"timeout": 30}
    if offset is not None:
        params["offset"] = offset
    url = f"https://api.telegram.org/bot{token}/getUpdates?" + urlencode(params)
    with urllib.request.urlopen(url, timeout=45) as r:
        return json.load(r)


async def camera_alert_bot() -> None:
    """Long-poll Telegram for 321Bot commands (/armar /desarmar /estado). Only the
    configured recipients may command it; the armed flag is shared with the watchdog."""
    if not settings.TELEGRAM_TOKEN or not settings.TELEGRAM_CHAT_ID:
        return
    allowed = {c.strip() for c in re.split(r"[,\s]+", settings.TELEGRAM_CHAT_ID) if c.strip()}
    offset = _camwatch_load().get("tg_offset")
    while True:
        try:
            resp = await asyncio.to_thread(_cambot_get_updates, offset)
            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                d = _camwatch_load(); d["tg_offset"] = offset; _camwatch_save(d)
                msg = upd.get("message") or {}
                chat_id = str(msg.get("chat", {}).get("id"))
                if chat_id not in allowed:
                    continue  # only configured recipients may command
                text = msg.get("text", "")
                if text:
                    await asyncio.to_thread(_cambot_handle, text, chat_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — network blip / 409 after a restart → retry
            await asyncio.sleep(2)
