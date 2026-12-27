"""Greeniac CCTV person detector (runs on the PC with the RTX 3060).

Reads the Garage camera's RTSP stream through ffmpeg (robust + lets us downscale
and cap the frame rate), runs YOLO person detection on the GPU, and sends a
Telegram alert with an annotated snapshot whenever a person appears. A cooldown
avoids spamming while someone stays in frame.

Config is read from ai/.env (see .env.example). Run:  python detect.py
"""

import datetime
import json
import os
import pathlib
import subprocess
import threading
import time

import cv2
import numpy as np
import requests
import torch
from dotenv import load_dotenv
from ultralytics import YOLO

import singleton
import state as st

# Face recognition is optional — a broken insightface install must never kill
# the detector. We import lazily and disable gracefully on any failure.
_faces_mod = None
try:
    import faces as _faces_mod
except Exception as _face_import_err:  # noqa: BLE001
    print(f"[detect] face recognition unavailable (import faces failed): {_face_import_err}",
          flush=True)

load_dotenv(pathlib.Path(__file__).with_name(".env"))

# Which camera this detector instance watches. Default "garage" keeps the original
# single-camera behaviour; the wrapper detect_patiopapas.py sets DETECT_CAMERA to
# run a second instance for another camera.
CAMERA = os.getenv("DETECT_CAMERA", "garage").strip().lower()
_CAM_LABELS = {"garage": "Rasmus", "patiopapas": "Patio Papás", "pasillo": "Pasillo", "cam1": "Patio Papás 2", "cam2": "Garage"}
CAM_LABEL = _CAM_LABELS.get(CAMERA, CAMERA)
_SINGLE_PORTS = {"garage": 47811, "patiopapas": 47816, "pasillo": 47820, "cam1": 47821, "cam2": 47822}
SINGLE_PORT = _SINGLE_PORTS.get(CAMERA, 47811)

# RTSP: garage keeps RTSP_URL; other cameras use DETECT_RTSP_<CAM>.
RTSP_URL = (os.environ["RTSP_URL"] if CAMERA == "garage"
            else os.environ[f"DETECT_RTSP_{CAMERA.upper()}"])
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
MODEL = os.getenv(f"MODEL_{CAMERA.upper()}") or os.getenv("MODEL", "yolo11n.pt")  # per-camera override
CONF = float(os.getenv("CONF", "0.5"))
COOLDOWN = int(os.getenv("COOLDOWN_SECONDS", "60"))
FPS = os.getenv("FPS", "3")          # frames per second to analyse
WIDTH = int(os.getenv("WIDTH", "960"))   # analysis width (16:9 → height derived)
IMGSZ = int(os.getenv("IMGSZ", "640"))   # YOLO inference size (bigger = sees farther)
CONFIRM_FRAMES = int(os.getenv("CONFIRM_FRAMES", "2"))  # frames in a row before alerting
# If no frame arrives for this long, the RTSP read has frozen (ffmpeg hung on a dead
# stream with the pipe still open → read() blocks forever, no error). A watchdog kills
# ffmpeg so the read unblocks and the loop reconnects. This is what keeps detection
# self-healing instead of silently going mute until someone restarts it by hand.
FREEZE_TIMEOUT = int(os.getenv("FREEZE_TIMEOUT_SECONDS", "30"))
EVENT_DIR = pathlib.Path(os.getenv("EVENT_DIR") or pathlib.Path(__file__).with_name("events"))
PI_EVENTS_URL = os.getenv("PI_EVENTS_URL", "")      # Pi endpoint to push events to
PI_INGEST_TOKEN = os.getenv("PI_INGEST_TOKEN", "")  # shared secret for that endpoint

# ── Face recognition config ───────────────────────────────────────────────────
# Effective only when _faces_mod loaded successfully above.
FACE_REC_ENABLED = os.getenv("FACE_REC_ENABLED", "1") not in ("0", "false", "False", "")
FACE_REC_CAMERAS = set(os.getenv("FACE_REC_CAMERAS", "garage patiopapas").split())
UNKNOWN_ALERT_BURST = int(os.getenv("UNKNOWN_ALERT_BURST", "5"))
UNKNOWN_ALERT_GAP = float(os.getenv("UNKNOWN_ALERT_GAP_SECONDS", "1.5"))

HEIGHT = int(WIDTH * 9 / 16)  # camera is 16:9 (3840x2160)
PERSON_CLASS = 0              # COCO class id for "person"
# Animal classes to suppress false person detections (e.g. dog/cat bounding boxes
# that YOLO mislabels as "person"). COCO: cat=15, dog=16.
ANIMAL_CLASSES: set[int] = {int(c) for c in os.getenv("ANIMAL_CLASSES", "15 16").split()}
# Minimum IoU between a person-box and an animal-box to consider the person-box
# a false positive. Only suppressed when animal.conf >= person.conf.
ANIMAL_SUPPRESS_IOU = float(os.getenv("ANIMAL_SUPPRESS_IOU", "0.5"))
FRAME_BYTES = WIDTH * HEIGHT * 3
EVENT_DIR.mkdir(parents=True, exist_ok=True)


# ── Animal-suppression helpers ────────────────────────────────────────────────

def _iou(a: list[float], b: list[float]) -> float:
    """Return IoU of two boxes [x1, y1, x2, y2].  Pure function; no torch."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    inter_w = max(0.0, ix2 - ix1)
    inter_h = max(0.0, iy2 - iy1)
    inter = inter_w * inter_h
    if inter == 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def _filter_real_persons(
    persons: list[dict],
    animals: list[dict],
    iou_thr: float,
) -> list[dict]:
    """Return person-boxes not explained by an overlapping animal detection.

    A person-box is discarded when there exists an animal-box such that:
      IoU(person, animal) >= iou_thr  AND  animal["conf"] >= person["conf"]

    This keeps a high-confidence person standing next to a dog (person.conf >
    dog.conf) while removing the spurious low-confidence "person" box that YOLO
    sometimes overlays on the dog itself.

    Each item in persons/animals is a dict: {"conf": float, "box": [x1,y1,x2,y2]}
    Pure function — no side effects, easy to unit-test.
    """
    if not animals:
        return persons
    real: list[dict] = []
    for p in persons:
        suppressed = False
        for a in animals:
            if _iou(p["box"], a["box"]) >= iou_thr and a["conf"] >= p["conf"]:
                suppressed = True
                break
        if not suppressed:
            real.append(p)
    return real


def post_event(photo_path: pathlib.Path, ts: str, count: int,
               embedding: str | None = None,
               faces_json: str | None = None) -> None:
    """Push a detection event (photo + metadata) to the Pi dashboard gallery.

    embedding:   optional base64 string of 512 float32 face embedding bytes
                 (primary / largest face — kept for backward compatibility).
    faces_json:  optional JSON string of [{embedding, bbox:[x1,y1,x2,y2]}, ...]
                 for all faces in the frame, ordered by size desc (Phase 2).
    """
    if not PI_EVENTS_URL or not PI_INGEST_TOKEN:
        return
    try:
        data: dict = {"camera": CAMERA, "ts": ts, "count": count}
        if embedding:
            data["embedding"] = embedding
        if faces_json:
            data["faces"] = faces_json
        with open(photo_path, "rb") as fh:
            requests.post(
                PI_EVENTS_URL,
                data=data,
                files={"image": fh},
                headers={"X-Ingest-Token": PI_INGEST_TOKEN},
                timeout=10,
            )
    except Exception as exc:  # pushing events must never break detection
        print("post_event error:", exc, flush=True)


def send_telegram(photo_path: pathlib.Path, caption: str) -> None:
    """Send an annotated snapshot to the configured Telegram chat."""
    if not TG_TOKEN or not TG_CHAT:
        print("  (Telegram sin configurar en .env)")
        return
    try:
        with open(photo_path, "rb") as fh:
            resp = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto",
                data={"chat_id": TG_CHAT, "caption": caption},
                files={"photo": fh},
                timeout=30,
            )
        if not resp.ok:
            print("  Telegram error:", resp.status_code, resp.text[:200])
    except Exception as exc:  # network hiccups must not kill the detector
        print("  Telegram exception:", exc)


def send_telegram_text(text: str) -> None:
    """Send a text-only message to the configured Telegram chat."""
    if not TG_TOKEN or not TG_CHAT:
        return
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data={"chat_id": TG_CHAT, "text": text},
            timeout=30,
        )
        if not resp.ok:
            print("  Telegram text error:", resp.status_code, resp.text[:200])
    except Exception as exc:  # network hiccups must not kill the detector
        print("  Telegram text exception:", exc)


def _kill_proc_tree(proc: subprocess.Popen | None) -> None:
    """Kill ffmpeg AND every child process it spawned (e.g. Chocolatey shim → real ffmpeg).

    On Windows ``proc.kill()`` only terminates the direct shim process, leaving the
    real ``ffmpeg.exe`` orphaned and holding the stdout pipe open forever — which
    permanently deadlocks ``proc.stdout.read()``. ``taskkill /F /T`` kills the tree.
    """
    if proc is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        elif proc.poll() is None:
            proc.kill()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def _notify_async(photo_path: pathlib.Path, ts: str, count: int,
                  alert: bool, caption: str, alert_kind: str = "normal",
                  embedding: str | None = None,
                  faces_json: str | None = None) -> None:
    """Push event to the Pi and (if armed) send the Telegram alert off the frame loop.

    Network timeouts (Telegram/Pi hiccups) must never stall frame reading or trip
    the freeze watchdog.

    alert_kind: "normal" | "known" | "unknown"
      - normal  → single photo + caption (original behaviour)
      - known   → single photo + caption with person name(s)
      - unknown → photo + caption, then (UNKNOWN_ALERT_BURST-1) extra text messages
    embedding:   base64 primary face embedding forwarded to the Pi ingest endpoint.
    faces_json:  JSON string of all faces [{embedding, bbox}] for multi-face storage.
    """
    post_event(photo_path, ts, count, embedding=embedding, faces_json=faces_json)
    if not alert:
        return
    send_telegram(photo_path, caption)
    if alert_kind == "unknown":
        for _ in range(UNKNOWN_ALERT_BURST - 1):
            time.sleep(UNKNOWN_ALERT_GAP)
            send_telegram_text(f"🚨 DESCONOCIDO en {CAM_LABEL} — ¡revisa!")


def open_stream() -> subprocess.Popen:
    """Start ffmpeg decoding the RTSP stream to raw BGR frames at a reduced
    resolution and frame rate."""
    cmd = [
        "ffmpeg", "-nostdin", "-loglevel", "error",
        "-rtsp_transport", "tcp", "-timeout", "15000000", "-fflags", "nobuffer",
        "-i", RTSP_URL,
        "-an", "-vf", f"fps={FPS},scale={WIDTH}:{HEIGHT}",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1",
    ]
    return subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _freeze_watchdog(ctx: dict) -> None:
    """Kill the whole ffmpeg process tree if no frame arrived for FREEZE_TIMEOUT seconds.

    A hung RTSP read keeps the pipe open with no data forever, so ``read()`` blocks
    and no exception is ever raised. Killing the full process tree closes the write
    end of the pipe so ``read()`` returns EOF and the main loop reconnects cleanly.
    """
    while True:
        time.sleep(5)
        proc = ctx.get("proc")
        if proc is None:
            continue  # no live stream to watch (starting up / already reconnecting)
        if time.time() - ctx["last_frame"] > FREEZE_TIMEOUT:
            print(f"[{datetime.datetime.now():%H:%M:%S}] stream congelado "
                  f"({FREEZE_TIMEOUT}s sin frames) → reiniciando", flush=True)
            ctx["last_frame"] = time.time()  # don't re-kill the next proc immediately
            _kill_proc_tree(proc)


# Consecutive frames that arrived fine but failed to be analysed before giving up.
MAX_ANALYSIS_FAILURES = 5


def _must_restart(exc: Exception, failures: int) -> bool:
    """True if only a new process can recover.

    After a CUDA fault (e.g. illegal memory access) the GPU context of this process is
    dead: every later inference fails, so reconnecting the stream loops forever while the
    log keeps moving and the watchdogs see it as healthy. Out-of-memory is recoverable.
    """
    msg = str(exc).lower()
    if "out of memory" in msg:
        return failures >= MAX_ANALYSIS_FAILURES
    return "cuda error" in msg or failures >= MAX_ANALYSIS_FAILURES


def main() -> None:
    os.chdir(pathlib.Path(__file__).resolve().parent)  # cwd = ai/ (any launcher)
    guard = singleton.single_instance(SINGLE_PORT)  # noqa: F841  (kept alive)
    log_name = "detector.log" if CAMERA == "garage" else f"detector_{CAMERA}.log"
    singleton.redirect_log(pathlib.Path(__file__).with_name(log_name))
    print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] --- detector '{CAMERA}' arrancando ---")
    print(f"Cargando modelo {MODEL} en GPU…")
    model = YOLO(MODEL)
    model.to("cuda")
    print("Modelo en:", next(model.model.parameters()).device)
    print(f"Analizando {WIDTH}x{HEIGHT} @ {FPS} fps (solo personas). Ctrl+C para detener.")

    last_alert = 0.0
    last_preview = 0.0
    last_person_write = 0.0
    last_animal_log = 0.0
    frames = 0
    streak = 0
    failures = 0        # consecutive frames received but not analysed
    analysing = False   # True between receiving a frame and finishing its inference
    last_beat = time.time()
    preview_path = EVENT_DIR / ("latest.jpg" if CAMERA == "garage" else f"latest_{CAMERA}.jpg")
    # Shared with the freeze watchdog: the current ffmpeg proc + last frame time.
    ctx: dict = {"proc": None, "last_frame": time.time()}
    threading.Thread(target=_freeze_watchdog, args=(ctx,), daemon=True).start()
    while True:
        proc = open_stream()
        ctx["proc"] = proc
        ctx["last_frame"] = time.time()  # grace period for ffmpeg to connect
        try:
            while True:
                raw = proc.stdout.read(FRAME_BYTES)
                if len(raw) < FRAME_BYTES:
                    raise RuntimeError("stream terminado/cortado")
                frame = np.frombuffer(raw, np.uint8).reshape((HEIGHT, WIDTH, 3))
                frames += 1
                analysing = True
                ctx["last_frame"] = time.time()  # feed the freeze watchdog

                # Save a recent frame so the bot's /foto is instant and does not
                # open a second camera connection (the camera won't share a stream).
                if time.time() - last_preview >= 2:
                    cv2.imwrite(str(preview_path), frame)
                    last_preview = time.time()

                # Heartbeat so the log shows it is alive.
                if time.time() - last_beat >= 30:
                    print(f"[{datetime.datetime.now():%H:%M:%S}] vivo — {frames} frames analizados",
                          flush=True)
                    last_beat = time.time()

                # Detect persons AND animals together so we can suppress
                # person-boxes that are really just the dog/cat being mislabelled.
                _detect_classes = [PERSON_CLASS] + sorted(ANIMAL_CLASSES)
                result = model.predict(frame, classes=_detect_classes, conf=CONF,
                                       imgsz=IMGSZ, device=0, verbose=False)[0]
                analysing = False
                failures = 0
                if len(result.boxes) == 0:
                    streak = 0
                    continue

                # Split detections into persons and animals.
                persons: list[dict] = []
                animals: list[dict] = []
                for box in result.boxes:
                    cls_id = int(box.cls)
                    entry = {
                        "conf": float(box.conf),
                        "box": [float(v) for v in box.xyxy[0]],
                    }
                    if cls_id == PERSON_CLASS:
                        persons.append(entry)
                    elif cls_id in ANIMAL_CLASSES:
                        animals.append(entry)

                # Filter out person-boxes that are explained by an animal.
                try:
                    real_persons = _filter_real_persons(persons, animals, ANIMAL_SUPPRESS_IOU)
                except Exception as _filt_err:  # noqa: BLE001 — fail-safe: treat all as real
                    print(f"[detect] animal filter error (degrading gracefully): {_filt_err}",
                          flush=True)
                    real_persons = persons

                if len(real_persons) == 0:
                    streak = 0
                    # Throttle the log so a dog lingering in frame (5 fps) doesn't flood it.
                    if animals and time.time() - last_animal_log >= 30:
                        last_animal_log = time.time()
                        print(f"[{datetime.datetime.now():%H:%M:%S}] {CAMERA}: "
                              f"solo animal(es) detectado(s), sin alerta de persona", flush=True)
                    continue

                # Require the person to appear in several frames in a row before
                # alerting (filters out one-frame false positives).
                streak += 1
                if streak < CONFIRM_FRAMES:
                    continue
                # Mark the moment a person is present so the bark detector can fuse
                # audio+video (bark + recent person = real alert). Throttled.
                now_fuse = time.time()
                if now_fuse - last_person_write >= 2:
                    # Mark person-present for THIS camera's bark detector (audio+video fusion).
                    st.update(**{f"last_person_ts_{CAMERA}": now_fuse})
                    last_person_write = now_fuse
                now = time.time()
                if now - last_alert < COOLDOWN:
                    continue
                last_alert = now

                ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                path = EVENT_DIR / f"person_{CAMERA}_{ts}.jpg"
                # result.plot() draws ALL detected boxes (persons + animals) which
                # is intentional — seeing "dog 0.9" over Chato is informative.
                cv2.imwrite(str(path), result.plot())
                count = len(real_persons)  # only real persons, not animals
                # Record the event for the bot's /ultimo (Garage drives the bot).
                if CAMERA == "garage":
                    st.update(last_event=str(path), last_event_ts=ts)
                # Push to Pi gallery + notify Telegram in the background so slow
                # network calls never block frame reading or trigger the watchdog.
                alert = st.should_alert()

                # ── Face embeddings (always; fail-safe) ───────────────────────
                # Compute embeddings for ALL faces in the clean frame (no YOLO
                # annotations) so every face can be labelled/identified later.
                # ~1 call per COOLDOWN period — acceptable GPU cost.
                faces_list: list[dict] = []
                emb_b64: str | None = None
                if FACE_REC_ENABLED and CAMERA in FACE_REC_CAMERAS and _faces_mod is not None:
                    try:
                        faces_list = _faces_mod.embed_all(frame)
                    except Exception:  # noqa: BLE001
                        faces_list = []
                    # Primary embedding = first (largest) face; kept for backward compat.
                    if faces_list:
                        emb_b64 = faces_list[0]["embedding"]

                faces_json: str | None = json.dumps(faces_list) if faces_list else None

                # ── Face recognition classification ───────────────────────────
                # Uses the clean frame (no boxes) so the face model sees the
                # person's face without YOLO annotations on top of it.
                # Only runs when armed — wasted work if we won't alert anyway.
                alert_kind = "normal"
                caption_names: list[str] = []
                if alert and FACE_REC_ENABLED and CAMERA in FACE_REC_CAMERAS and _faces_mod is not None:
                    try:
                        face_results = _faces_mod.identify(frame)
                    except Exception:  # noqa: BLE001
                        face_results = []
                    if face_results:
                        unknowns = [r for r in face_results if r["name"] is None]
                        if unknowns:
                            alert_kind = "unknown"
                        else:
                            alert_kind = "known"
                            # De-duplicate while preserving order.
                            seen: set[str] = set()
                            for r in face_results:
                                if r["name"] not in seen:
                                    caption_names.append(r["name"])
                                    seen.add(r["name"])
                    # else: no face large enough → keep alert_kind "normal"

                # Build caption and console log based on classification.
                if alert:
                    if alert_kind == "known":
                        names_str = ", ".join(caption_names)
                        caption = f"👤 {names_str} en {CAM_LABEL}\n{ts}"
                        print(f"ALERTA {CAMERA} {ts} — CONOCIDO: {names_str}", flush=True)
                    elif alert_kind == "unknown":
                        caption = (f"🚨🚨 DESCONOCIDO en {CAM_LABEL}\n"
                                   f"{ts} · {count} persona(s) — ¡revisa la cámara!")
                        print(f"ALERTA {CAMERA} {ts} — DESCONOCIDO ({count} persona(s))", flush=True)
                    else:
                        caption = f"👤 Persona detectada en {CAM_LABEL}\n{ts} · {count} persona(s)"
                        print(f"ALERTA {CAMERA} {ts} — {count} persona(s)", flush=True)
                else:
                    caption = f"👤 Persona detectada en {CAM_LABEL}\n{ts} · {count} persona(s)"
                    print(f"DETECCION {CAMERA} {ts} (desarmado/fuera de horario, sin alerta)", flush=True)

                threading.Thread(
                    target=_notify_async,
                    args=(path, ts, count, alert, caption, alert_kind),
                    kwargs={"embedding": emb_b64, "faces_json": faces_json},
                    daemon=True,
                ).start()
        except KeyboardInterrupt:
            print("Detenido.", flush=True)
            ctx["proc"] = None
            _kill_proc_tree(proc)
            break
        except Exception as exc:
            print(f"Error de stream, reconectando en 5s: {exc}", flush=True)
            ctx["proc"] = None
            _kill_proc_tree(proc)
            failures = failures + 1 if analysing else 0
            analysing = False
            if _must_restart(exc, failures):
                print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] GPU/análisis irrecuperable "
                      f"→ cerrando para que la bandeja lo relance", flush=True)
                os._exit(1)  # skip CUDA teardown, which can hang on a dead context
            if "out of memory" in str(exc).lower():
                torch.cuda.empty_cache()
            time.sleep(5)
        finally:
            ctx["proc"] = None
            _kill_proc_tree(proc)
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    main()
