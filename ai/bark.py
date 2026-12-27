"""Greeniac bark detector — listens to the Garage camera's audio and flags barks.

Runs on the PC (reuses the torch+CUDA venv). Reads the camera's audio via ffmpeg,
runs PANNs (CNN14, AudioSet) on ~1s windows on the GPU, and detects dog-bark events.

Audio+video fusion: a bark while a person is (or was just) on camera is an **alert**
(someone is at the door); a bark with nobody visible is logged as ambient (wind /
other dogs). The person detector writes ``last_person_ts`` to state.json; we read it.

Config in ai/.env. Single-instance guarded. Managed by the tray app.
"""

import collections
import datetime
import os
import pathlib
import shutil
import subprocess
import threading
import time
import wave

import numpy as np
import requests
from dotenv import load_dotenv
from panns_inference import AudioTagging
from panns_inference.config import labels

import bark_rules
import singleton
import state as st

load_dotenv(pathlib.Path(__file__).with_name(".env"))

# Which camera this bark detector listens to. Default "garage" keeps the original
# behaviour; bark_patiopapas.py sets BARK_CAMERA to run a second instance.
CAMERA = os.getenv("BARK_CAMERA", "garage").strip().lower()
_CAM_LABELS = {"garage": "Rasmus", "patiopapas": "Patio Papás", "cam1": "Patio Papás 2", "cam2": "Garage"}
CAM_LABEL = _CAM_LABELS.get(CAMERA, CAMERA)
_SINGLE_PORTS = {"garage": 47815, "patiopapas": 47817, "cam1": 47823, "cam2": 47824}
SINGLE_PORT = _SINGLE_PORTS.get(CAMERA, 47815)

# RTSP audio source: garage uses BARK_RTSP (its sub carries audio); other cameras use
# BARK_RTSP_<CAM>. open_audio() pulls ONLY the audio track, so a camera whose sub is
# already maxed on connections can serve bark from its main stream cheaply.
if CAMERA == "garage":
    RTSP = os.getenv("BARK_RTSP") or os.environ["RTSP_URL"]
else:
    RTSP = os.environ[f"BARK_RTSP_{CAMERA.upper()}"]
EVENT_DIR = pathlib.Path(os.getenv("EVENT_DIR") or pathlib.Path(__file__).with_name("events"))
BARK_DIR = EVENT_DIR / "bark"
# During calibration we log every candidate bark above this low floor (so the webapp
# shows real scores to tune with). Telegram alerts use the stricter BARK_ALERT_CONF.
BARK_LOG_CONF = float(os.getenv("BARK_LOG_CONF", "0.15"))
BARK_ALERT_CONF = float(os.getenv("BARK_ALERT_CONF", "0.65"))
# Telegram only for sustained episodes: this many seconds of barking (silences up to
# BARK_EPISODE_GAP allowed) whose average score reaches the alert threshold. The
# cooldown is shared by all cameras, since several microphones hear the same dog.
BARK_SUSTAIN_SECONDS = int(os.getenv("BARK_SUSTAIN_SECONDS", "30"))
BARK_EPISODE_GAP = int(os.getenv("BARK_EPISODE_GAP", "20"))
BARK_SHARED_COOLDOWN = int(os.getenv("BARK_SHARED_COOLDOWN", "1800"))
# Loudness at the microphone: separates Rasmus (next to the garage camera) from distant
# dogs. Only the cameras listed here notify; the rest keep logging to the webapp.
BARK_MIN_PEAK_DB = float(os.getenv("BARK_MIN_PEAK_DB", "-10"))
BARK_ALERT_CAMERAS = set(os.getenv("BARK_ALERT_CAMERAS", "garage").replace(",", " ").split())
BARK_CONFIRM = int(os.getenv("BARK_CONFIRM", "2"))        # consecutive windows before logging
BARK_COOLDOWN = int(os.getenv("BARK_COOLDOWN", "10"))     # seconds between logged events
# Broken-glass detection runs in parallel to barks (same model, same window). Glass
# is a brief, loud event, so it confirms in a single window and alerts on its own
# (no person fusion). Toggle off with GLASS_ENABLED=0.
GLASS_ENABLED = os.getenv("GLASS_ENABLED", "1").strip() not in ("", "0")
GLASS_LOG_CONF = float(os.getenv("GLASS_LOG_CONF", "0.20"))
GLASS_ALERT_CONF = float(os.getenv("GLASS_ALERT_CONF", "0.50"))
GLASS_CONFIRM = int(os.getenv("GLASS_CONFIRM", "1"))       # consecutive windows before logging
GLASS_COOLDOWN = int(os.getenv("GLASS_COOLDOWN", "15"))    # seconds between logged events
GLASS_ALERT_COOLDOWN = int(os.getenv("GLASS_ALERT_COOLDOWN", "60"))
FUSION_WINDOW = int(os.getenv("FUSION_WINDOW_SECONDS", "20"))  # person "recent" window
FREEZE_TIMEOUT = int(os.getenv("BARK_FREEZE_TIMEOUT_SECONDS", "45"))
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
PI_BARK_URL = os.getenv("PI_BARK_URL", "")               # Pi endpoint to push bark events
PI_INGEST_TOKEN = os.getenv("PI_INGEST_TOKEN", "")

SR = 32000                 # PANNs expects 32 kHz
WIN = SR                   # 1-second analysis window
WIN_BYTES = WIN * 2        # 16-bit mono
CLIP_SECONDS = 3           # audio saved around each bark (for listening in the webapp)
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
EVENT_DIR.mkdir(parents=True, exist_ok=True)
BARK_DIR.mkdir(parents=True, exist_ok=True)


def save_wav(path: pathlib.Path, pcm: bytes) -> None:
    """Write raw 16-bit mono 32 kHz PCM as a WAV the browser can play."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)


def push_bark(ts: str, score: float, person: bool, wav_path: pathlib.Path,
              jpg_path: pathlib.Path | None, kind: str = "bark") -> None:
    """Send a bark/glass event (score + context + audio clip + snapshot) to the Pi."""
    if not PI_BARK_URL or not PI_INGEST_TOKEN:
        return
    files: dict = {}
    try:
        files["audio"] = open(wav_path, "rb")
        if jpg_path and jpg_path.exists():
            files["image"] = open(jpg_path, "rb")
        requests.post(
            PI_BARK_URL,
            data={"camera": CAMERA, "ts": ts, "score": f"{score:.3f}",
                  "person": "1" if person else "0", "kind": kind},
            files=files,
            headers={"X-Ingest-Token": PI_INGEST_TOKEN},
            timeout=10,
        )
    except Exception as exc:  # noqa: BLE001 — pushing must never break detection
        print("push_bark error:", exc, flush=True)
    finally:
        for f in files.values():
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass


def send_telegram_bark(jpg_path: pathlib.Path | None, wav_path: pathlib.Path,
                       caption: str, sound_label: str = "Ladrido") -> None:
    """Send a Telegram audio alert (camera snapshot + 3s audio clip right below).

    ``sound_label`` sets the audio title (e.g. "Ladrido" / "Vidrio"); the caption
    is provided by the caller.
    """
    if not TG_TOKEN or not TG_CHAT:
        return
    api = f"https://api.telegram.org/bot{TG_TOKEN}"
    try:
        if jpg_path and jpg_path.exists():
            with open(jpg_path, "rb") as fh:
                resp = requests.post(
                    f"{api}/sendPhoto",
                    data={"chat_id": TG_CHAT, "caption": caption},
                    files={"photo": fh},
                    timeout=30,
                )
        else:
            resp = requests.post(
                f"{api}/sendMessage",
                data={"chat_id": TG_CHAT, "text": caption},
                timeout=20,
            )
        if not resp.ok:
            print("  Telegram bark error:", resp.status_code, resp.text[:200], flush=True)
    except Exception as exc:  # noqa: BLE001
        print("  Telegram bark exception:", exc, flush=True)

    # Attach the 3s audio clip silently so the phone only notifies once.
    if wav_path and wav_path.exists():
        try:
            with open(wav_path, "rb") as fh:
                resp = requests.post(
                    f"{api}/sendAudio",
                    data={
                        "chat_id": TG_CHAT,
                        "title": f"{sound_label} · {CAM_LABEL}",
                        "disable_notification": "true",
                    },
                    files={"audio": (wav_path.name, fh, "audio/wav")},
                    timeout=30,
                )
            if not resp.ok:
                print("  Telegram bark audio error:", resp.status_code, resp.text[:200], flush=True)
        except Exception as exc:  # noqa: BLE001
            print("  Telegram bark audio exception:", exc, flush=True)


def _handle_bark_async(ts: str, score: float, person: bool, wav_path: pathlib.Path,
                       jpg_path: pathlib.Path | None, notify: bool, caption: str,
                       kind: str = "bark", sound_label: str = "Ladrido") -> None:
    push_bark(ts, score, person, wav_path, jpg_path, kind=kind)
    if notify:
        send_telegram_bark(jpg_path, wav_path, caption, sound_label=sound_label)


def _kill_proc_tree(proc: subprocess.Popen | None) -> None:
    """Kill ffmpeg AND every child process it spawned (e.g. Chocolatey shim → real ffmpeg)."""
    if proc is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                creationflags=_NOWIN,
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


def _freeze_watchdog(ctx: dict) -> None:
    """Kill the ffmpeg tree if no audio window arrives for FREEZE_TIMEOUT seconds."""
    while True:
        time.sleep(5)
        proc = ctx.get("proc")
        if proc is None:
            continue
        if time.time() - ctx["last_chunk"] > FREEZE_TIMEOUT:
            print(f"[{datetime.datetime.now():%H:%M:%S}] audio congelado "
                  f"({FREEZE_TIMEOUT}s sin datos) → reiniciando", flush=True)
            ctx["last_chunk"] = time.time()
            _kill_proc_tree(proc)

# Specific canine classes (exclude generic "Animal"/"Domestic animals" to avoid
# false positives from cats, birds, etc.).
_DOG_NAMES = {"dog", "bark", "bow-wow", "growling", "howl", "yip", "whimper (dog)"}
DOG_IDX = [i for i, lbl in enumerate(labels) if lbl.strip().lower() in _DOG_NAMES]

# Broken-glass classes (AudioSet): Glass, Shatter, Smash/crash, Breaking.
_GLASS_NAMES = {"shatter", "glass", "breaking", "smash, crash"}
GLASS_IDX = [i for i, lbl in enumerate(labels) if lbl.strip().lower() in _GLASS_NAMES]


def open_audio() -> subprocess.Popen:
    """ffmpeg piping the camera audio as raw 16-bit mono 32 kHz PCM."""
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        # Only set up the audio track — avoids transporting the video (light, and a
        # different stream slot than the video consumers).
        "-rtsp_transport", "tcp", "-timeout", "15000000",
        "-allowed_media_types", "audio", "-i", RTSP,
        "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "pipe:1",
    ]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=_NOWIN)


def main() -> None:
    os.chdir(pathlib.Path(__file__).resolve().parent)
    guard = singleton.single_instance(SINGLE_PORT)  # noqa: F841 — kept alive
    log_name = "bark.log" if CAMERA == "garage" else f"bark_{CAMERA}.log"
    singleton.redirect_log(pathlib.Path(__file__).with_name(log_name))
    print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] --- detector de ladridos '{CAMERA}' arrancando ---")
    print(f"Cargando PANNs (CNN14) en GPU… clases caninas: {len(DOG_IDX)}, "
          f"clases vidrio: {len(GLASS_IDX)} (vidrio {'ON' if GLASS_ENABLED else 'OFF'})")
    at = AudioTagging(checkpoint_path=None, device="cuda")
    print(f"Escuchando audio @ {SR} Hz. Log>= {BARK_LOG_CONF}, alerta>= {BARK_ALERT_CONF}, "
          f"confirm={BARK_CONFIRM}, cooldown={BARK_COOLDOWN}s/{BARK_SHARED_COOLDOWN}s, "
          f"sostenido>={BARK_SUSTAIN_SECONDS}s, pico>={BARK_MIN_PEAK_DB:.0f}dB, "
          f"Telegram {'ON' if CAMERA in BARK_ALERT_CAMERAS else 'OFF'}.")
    if GLASS_ENABLED:
        print(f"Vidrio: log>= {GLASS_LOG_CONF}, alerta>= {GLASS_ALERT_CONF}, "
              f"confirm={GLASS_CONFIRM}, cooldown={GLASS_COOLDOWN}s/{GLASS_ALERT_COOLDOWN}s.")

    preview = EVENT_DIR / ("latest.jpg" if CAMERA == "garage" else f"latest_{CAMERA}.jpg")
    last_log = 0.0
    episode = bark_rules.BarkEpisode(BARK_SUSTAIN_SECONDS, BARK_EPISODE_GAP)
    alert_stamp = BARK_DIR / ".last_bark_alert"
    streak = 0
    glass_streak = 0
    glass_last_log = 0.0
    glass_last_tg = 0.0
    windows = 0
    last_beat = time.time()
    ctx: dict = {"proc": None, "last_chunk": time.time()}
    threading.Thread(target=_freeze_watchdog, args=(ctx,), daemon=True).start()

    while True:
        proc = open_audio()
        ctx["proc"] = proc
        ctx["last_chunk"] = time.time()
        buf = b""
        ring: collections.deque[bytes] = collections.deque(maxlen=CLIP_SECONDS)  # ~3s of audio
        try:
            while True:
                chunk = proc.stdout.read(WIN_BYTES - len(buf))
                if not chunk:
                    raise RuntimeError("audio del stream cortado")
                ctx["last_chunk"] = time.time()
                buf += chunk
                if len(buf) < WIN_BYTES:
                    continue
                window = buf
                buf = b""
                ring.append(window)
                samples = np.frombuffer(window, np.int16).astype(np.float32) / 32768.0
                windows += 1

                out, _ = at.inference(samples[None, :])
                score = float(max(out[0][i] for i in DOG_IDX)) if DOG_IDX else 0.0
                glass_score = (float(max(out[0][i] for i in GLASS_IDX))
                               if (GLASS_ENABLED and GLASS_IDX) else 0.0)

                if time.time() - last_beat >= 60:
                    print(f"[{datetime.datetime.now():%H:%M:%S}] vivo — {windows} ventanas, "
                          f"último bark-score {score:.2f}", flush=True)
                    last_beat = time.time()

                # --- Broken-glass branch (parallel to barks; no person fusion). ---
                # Fail-safe: a crash here must never kill the audio loop.
                if glass_score >= GLASS_LOG_CONF:
                    try:
                        glass_streak += 1
                        g_now = time.time()
                        if (glass_streak >= GLASS_CONFIRM
                                and g_now - glass_last_log >= GLASS_COOLDOWN):
                            glass_last_log = g_now
                            g_ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                            g_wav = BARK_DIR / f"bark_{CAMERA}_{g_ts}.wav"
                            save_wav(g_wav, b"".join(ring))
                            g_jpg = None
                            if preview.exists() and time.time() - preview.stat().st_mtime < 12:
                                g_jpg = BARK_DIR / f"bark_{CAMERA}_{g_ts}.jpg"
                                shutil.copyfile(preview, g_jpg)
                            print(f"vidrio {CAMERA} {g_ts} — score {glass_score:.2f}", flush=True)

                            g_notify = False
                            g_caption = ""
                            if (glass_score >= GLASS_ALERT_CONF
                                    and g_now - glass_last_tg >= GLASS_ALERT_COOLDOWN
                                    and st.should_alert_bark()):
                                glass_last_tg = g_now
                                g_notify = True
                                g_caption = (f"🚨🔊 Posible vidrio roto en {CAM_LABEL}\n"
                                             f"{g_ts} · confianza {glass_score:.0%}")
                                print(f"ALERTA TG vidrio {CAMERA} {g_ts} — score {glass_score:.2f}", flush=True)

                            threading.Thread(
                                target=_handle_bark_async,
                                args=(g_ts, glass_score, False, g_wav, g_jpg,
                                      g_notify, g_caption, "glass", "Vidrio"),
                                daemon=True,
                            ).start()
                    except Exception as exc:  # noqa: BLE001 — glass must not break the loop
                        print(f"glass branch error: {exc!r}", flush=True)
                else:
                    glass_streak = 0

                if score < BARK_LOG_CONF:
                    streak = 0
                    continue
                streak += 1
                if streak < BARK_CONFIRM:
                    continue
                now = time.time()
                if now - last_log < BARK_COOLDOWN:
                    continue
                last_log = now

                ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                last_person = float(st.load().get(f"last_person_ts_{CAMERA}", 0) or 0)
                person_present = (now - last_person) < FUSION_WINDOW

                # Save the ~3s audio clip + a snapshot, then push to the Pi for the webapp.
                wav_path = BARK_DIR / f"bark_{CAMERA}_{ts}.wav"
                save_wav(wav_path, b"".join(ring))
                jpg_path = None
                if preview.exists() and time.time() - preview.stat().st_mtime < 12:
                    jpg_path = BARK_DIR / f"bark_{CAMERA}_{ts}.jpg"
                    shutil.copyfile(preview, jpg_path)

                tag = "ALERTA (persona)" if person_present else "ambiente"
                print(f"ladrido {CAMERA} {ts} — score {score:.2f} · {tag}", flush=True)

                state_now = st.load()
                thr = state_now.get("bark_threshold")
                alert_thr = float(thr) if thr is not None else BARK_ALERT_CONF
                notify = False
                caption = ""
                episode.add(now, score, bark_rules.peak_db(b"".join(ring)))
                if (CAMERA in BARK_ALERT_CAMERAS
                        and episode.should_alert(alert_thr, BARK_MIN_PEAK_DB)
                        and bark_rules.cooldown_ok(alert_stamp, now, BARK_SHARED_COOLDOWN)):
                    episode.alerted = True
                    if st.should_alert_bark():
                        bark_rules.mark_alert(alert_stamp, now)
                        notify = True
                        head = (f"🐕👤 Ladrido sostenido + persona en {CAM_LABEL}"
                                if person_present else f"🐕 Ladrido sostenido en {CAM_LABEL}")
                        caption = (f"{head}\n{ts} · {episode.duration:.0f} s ladrando · "
                                   f"volumen {episode.mean_peak:.0f} dB")
                        print(f"ALERTA TG ladrido {CAMERA} {ts} — score {episode.mean_score:.2f} "
                              f"· {episode.duration:.0f}s · {episode.mean_peak:.0f}dB (umbral {alert_thr:.2f})", flush=True)
                    else:
                        print(f"ladrido {CAMERA} {ts} >= {alert_thr:.2f} (alertas silenciadas/fuera de horario)", flush=True)

                threading.Thread(
                    target=_handle_bark_async,
                    args=(ts, score, person_present, wav_path, jpg_path, notify, caption),
                    daemon=True,
                ).start()
        except KeyboardInterrupt:
            ctx["proc"] = None
            _kill_proc_tree(proc)
            break
        except Exception as exc:  # noqa: BLE001 — reconnect on stream drop
            print(f"[{datetime.datetime.now():%H:%M:%S}] reconectando audio: {exc!r}", flush=True)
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
        time.sleep(2)


if __name__ == "__main__":
    main()
