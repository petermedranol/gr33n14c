"""Face recognition module for the Greeniac person detector (PC side).

Wraps InsightFace's buffalo_l model. Designed to be fail-safe: any error
returns [] so the caller's detection loop is never disrupted.

Usage:
    import faces
    results = faces.identify(frame_bgr)  # list[dict] or []
    emb_b64  = faces.embed_primary(frame_bgr)  # str | None

The local database (FACE_DB) is a .npz file built by enroll_faces.py.
It is reloaded automatically when its mtime changes — no restart needed
after re-enrolling faces.

The Pi-side database (GET /api/cctv/faces/db) is merged into the local one
at a configurable TTL (FACES_DB_REFRESH_SECONDS). If the Pi is unreachable,
the last fetched data is kept indefinitely.
"""

import base64
import logging
import os
import pathlib
import time
import urllib.request
import urllib.error

import numpy as np
from dotenv import load_dotenv

# Load ai/.env so this module works standalone (same pattern as transcoder.py).
_HERE = pathlib.Path(__file__).resolve().parent
load_dotenv(_HERE / ".env")

# ── Config ────────────────────────────────────────────────────────────────────
FACE_MODEL        = os.getenv("FACE_MODEL", "buffalo_l")
FACE_DB           = pathlib.Path(os.getenv("FACE_DB") or _HERE / "faces_db.npz")
FACE_DIR          = pathlib.Path(os.getenv("FACE_DIR") or _HERE / "faces")
FACE_SIM_THRESHOLD = float(os.getenv("FACE_SIM_THRESHOLD", "0.40"))
FACE_MIN_SIZE     = int(os.getenv("FACE_MIN_SIZE", "50"))
FACE_DET_SIZE     = int(os.getenv("FACE_DET_SIZE", "640"))

# How often to refresh the Pi-side known-faces DB (seconds). 0 = disabled.
FACES_DB_REFRESH_SECONDS = int(os.getenv("FACES_DB_REFRESH_SECONDS", "120"))

# Pi ingest endpoint (PI_EVENTS_URL) — used to derive the faces DB URL.
_PI_EVENTS_URL = os.getenv("PI_EVENTS_URL", "")
_PI_FACES_URL_ENV = os.getenv("PI_FACES_URL", "")
PI_INGEST_TOKEN = os.getenv("PI_INGEST_TOKEN", "")

def _derive_faces_url() -> str:
    """Derive /faces/db URL from PI_EVENTS_URL if PI_FACES_URL is not set explicitly."""
    if _PI_FACES_URL_ENV:
        return _PI_FACES_URL_ENV
    if _PI_EVENTS_URL:
        # e.g. http://192.168.1.250:8000/api/cctv/events/ingest
        #   → http://192.168.1.250:8000/api/cctv/faces/db
        return _PI_EVENTS_URL.replace("/events/ingest", "/faces/db")
    return ""

PI_FACES_URL = _derive_faces_url()

# ── Silence noisy loggers from insightface / onnxruntime ─────────────────────
logging.getLogger("insightface").setLevel(logging.ERROR)
logging.getLogger("onnxruntime").setLevel(logging.ERROR)

# ── Module-level state ────────────────────────────────────────────────────────
_app = None          # FaceAnalysis instance (lazy)
_app_ok = True       # set to False if the model fails to load (log once)

_db_embeddings: np.ndarray | None = None   # (N, 512) float32
_db_names: np.ndarray | None = None        # (N,) str
_db_mtime: float = 0.0                     # last seen mtime of FACE_DB

# Pi-side known faces (fetched over HTTP, merged with local NPZ).
_pi_embeddings: np.ndarray = np.zeros((0, 512), dtype=np.float32)
_pi_names: np.ndarray = np.array([], dtype=object)
_pi_last_refresh: float = 0.0  # epoch of last successful fetch


# ── Lazy model loader ─────────────────────────────────────────────────────────

def _get_app():
    """Return the FaceAnalysis app, creating it on first call.

    If initialisation fails the flag _app_ok is set to False and None is
    returned on every subsequent call (no repeated error spam).
    """
    global _app, _app_ok
    if _app is not None:
        return _app
    if not _app_ok:
        return None
    try:
        from insightface.app import FaceAnalysis  # noqa: PLC0415
        app = FaceAnalysis(
            name=FACE_MODEL,
            providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
        )
        app.prepare(ctx_id=0, det_size=(FACE_DET_SIZE, FACE_DET_SIZE))
        _app = app
        return _app
    except Exception as exc:  # noqa: BLE001
        print(f"[faces] ERROR al cargar modelo {FACE_MODEL}: {exc}", flush=True)
        _app_ok = False
        return None


# ── Database loader (auto-reload on mtime change) ─────────────────────────────

def _load_db() -> None:
    """Read FACE_DB from disk into module-level arrays.

    Called each time identify() is about to run, but only does I/O when the
    file actually changed (mtime check).
    """
    global _db_embeddings, _db_names, _db_mtime

    if not FACE_DB.exists():
        # No database yet — keep empty state.
        _db_embeddings = np.zeros((0, 512), dtype=np.float32)
        _db_names = np.array([], dtype=object)
        _db_mtime = 0.0
        return

    try:
        mtime = FACE_DB.stat().st_mtime
    except OSError:
        return  # file disappeared between exists() and stat(); keep old state

    if mtime == _db_mtime:
        return  # nothing changed

    try:
        data = np.load(str(FACE_DB), allow_pickle=True)
        emb = data["embeddings"].astype(np.float32)
        names = data["names"]
        _db_embeddings = emb
        _db_names = names
        _db_mtime = mtime
        print(f"[faces] DB cargada: {len(names)} embedding(s) desde {FACE_DB.name}",
              flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[faces] ERROR al leer {FACE_DB}: {exc}", flush=True)
        # Keep whatever we had before rather than wiping a good cache.


# ── Pi DB fetcher (TTL-based) ─────────────────────────────────────────────────

def _refresh_pi_db() -> None:
    """Fetch the known-faces DB from the Pi and update the in-memory cache.

    Called each time identify() runs, but only does a network round-trip when
    the TTL has expired. If the Pi is unreachable the last fetched data is kept.
    Does nothing if PI_FACES_URL is empty or FACES_DB_REFRESH_SECONDS is 0.
    """
    global _pi_embeddings, _pi_names, _pi_last_refresh

    if not PI_FACES_URL or FACES_DB_REFRESH_SECONDS <= 0:
        return
    now = time.monotonic()
    if now - _pi_last_refresh < FACES_DB_REFRESH_SECONDS:
        return  # still fresh

    try:
        import json as _json  # noqa: PLC0415
        req = urllib.request.Request(
            PI_FACES_URL,
            headers={"X-Ingest-Token": PI_INGEST_TOKEN},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = _json.loads(resp.read())
        faces = data.get("faces", [])
        if not faces:
            _pi_embeddings = np.zeros((0, 512), dtype=np.float32)
            _pi_names = np.array([], dtype=object)
        else:
            embs = np.stack([
                np.frombuffer(base64.b64decode(f["embedding"]), dtype=np.float32)
                for f in faces
            ])
            _pi_embeddings = embs
            _pi_names = np.array([f["name"] for f in faces], dtype=object)
        _pi_last_refresh = now
        print(f"[faces] Pi DB actualizada: {len(_pi_names)} embedding(s)", flush=True)
    except Exception as exc:  # noqa: BLE001 — keep last cached data on any error
        print(f"[faces] Pi DB no disponible ({exc}); usando caché anterior", flush=True)


# ── Public API ─────────────────────────────────────────────────────────────────

def known_count() -> int:
    """Return how many embeddings are stored in the current database."""
    _load_db()
    if _db_embeddings is None:
        return 0
    return len(_db_embeddings)


def embed_primary(frame_bgr) -> str | None:
    """Compute the face embedding for the largest face in the frame.

    Uses the InsightFace model (lazy-loaded). Takes the face with the largest
    bounding-box side, regardless of size thresholds or any enrolled database —
    the goal is to capture an embedding for every event so it can be labelled later.

    Returns:
        Base64 string of the L2-normalised float32 embedding (512 floats → 2048 bytes),
        or None if no face is detected, the model failed to load, or any error occurs.

    This function NEVER raises.
    """
    try:
        app = _get_app()
        if app is None:
            return None
        faces_detected = app.get(frame_bgr)
        if not faces_detected:
            return None
        # Pick the face with the largest bounding-box side (most prominent face).
        best = max(
            faces_detected,
            key=lambda f: max(f.bbox[2] - f.bbox[0], f.bbox[3] - f.bbox[1]),
        )
        emb: np.ndarray = best.normed_embedding.astype(np.float32)
        return base64.b64encode(emb.tobytes()).decode()
    except Exception as exc:  # noqa: BLE001
        print(f"[faces] embed_primary() error: {exc}", flush=True)
        return None


def embed_all(frame_bgr) -> list[dict]:
    """Compute face embeddings for every face detected in the frame.

    Returns one dict per face, ordered by bounding-box area (largest first):
        {"embedding": str, "bbox": [x1, y1, x2, y2]}

    ``embedding`` is a base64 string of the L2-normalised 512 float32 vector
    (2048 bytes), identical to what ``embed_primary`` returns for the best face.
    ``bbox`` elements are plain Python ints.

    Returns [] when no faces are found, the model failed to load, or any error
    occurs.  This function NEVER raises.
    """
    try:
        app = _get_app()
        if app is None:
            return []
        faces_detected = app.get(frame_bgr)
        if not faces_detected:
            return []
        # Sort by bounding-box area, largest first.
        def _area(f) -> float:
            x1, y1, x2, y2 = f.bbox
            return max(0.0, x2 - x1) * max(0.0, y2 - y1)
        faces_sorted = sorted(faces_detected, key=_area, reverse=True)
        result = []
        for face in faces_sorted:
            x1, y1, x2, y2 = face.bbox.astype(int)
            emb: np.ndarray = face.normed_embedding.astype(np.float32)
            result.append({
                "embedding": base64.b64encode(emb.tobytes()).decode(),
                "bbox": [int(x1), int(y1), int(x2), int(y2)],
            })
        return result
    except Exception as exc:  # noqa: BLE001
        print(f"[faces] embed_all() error: {exc}", flush=True)
        return []


def identify(frame_bgr) -> list[dict]:
    """Identify faces in a BGR frame against the enrolled database.

    Returns a list of dicts, one per detected face that is large enough to
    attempt recognition:
        {"name": str | None, "score": float, "bbox": [x1, y1, x2, y2]}

    name is None  → face detected but not matched (unknown).
    name is str   → matched to this known person.

    Returns [] on:
      - empty database (no one enrolled yet)  — fast short-circuit
      - model load failure
      - any unexpected error

    This function NEVER raises.
    """
    try:
        # Reload local DB if the file changed (re-enroll without restart).
        _load_db()

        # Refresh Pi-side known faces (TTL-gated; keeps last value on error).
        _refresh_pi_db()

        # Merge local NPZ + Pi DB into a single combined array.
        local_embs = _db_embeddings if _db_embeddings is not None else np.zeros((0, 512), dtype=np.float32)
        local_names = _db_names if _db_names is not None else np.array([], dtype=object)
        if len(_pi_embeddings) > 0:
            combined_embs = np.concatenate([local_embs, _pi_embeddings], axis=0)
            combined_names = np.concatenate([local_names, _pi_names])
        else:
            combined_embs = local_embs
            combined_names = local_names

        # Short-circuit: nobody enrolled in either source → behave as if face rec is off.
        if len(combined_embs) == 0:
            return []

        app = _get_app()
        if app is None:
            return []

        faces_detected = app.get(frame_bgr)
        results = []
        for face in faces_detected:
            x1, y1, x2, y2 = face.bbox.astype(int)
            side = max(x2 - x1, y2 - y1)
            if side < FACE_MIN_SIZE:
                continue  # too small / too far away to recognise reliably

            emb = face.normed_embedding  # already L2-normalised → dot = cosine
            # Cosine similarity against every enrolled embedding (merged).
            sims = combined_embs @ emb   # shape (N,)
            best_idx = int(np.argmax(sims))
            best_score = float(sims[best_idx])

            if best_score >= FACE_SIM_THRESHOLD:
                name = str(combined_names[best_idx])
            else:
                name = None  # unknown

            results.append({
                "name": name,
                "score": best_score,
                "bbox": [x1, y1, x2, y2],
            })

        return results

    except Exception as exc:  # noqa: BLE001
        print(f"[faces] identify() error: {exc}", flush=True)
        return []
