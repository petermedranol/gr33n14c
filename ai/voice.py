"""Greeniac indoor voice detector — listens to one camera and flags human voice.

Covers a blind spot: someone inside may never cross the camera, but can be heard.
PANNs (on the CPU, so it can't disturb the GPU detectors) tells voice from barks; the
clip is then transcribed locally by voice_transcribe.py, which lives in its own venv.
Household noises (doors, knocks, steps) are only logged.

Silent by default: events are saved in events/voice/ and Telegram stays quiet until
VOICE_ALERTS=1. Config in ai/.env. Single-instance guarded.
"""

import collections
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import threading
import time
import wave

os.environ["CUDA_VISIBLE_DEVICES"] = ""  # before torch: keep this process off the GPU

import numpy as np
import requests
from dotenv import load_dotenv

import singleton
import state as st
from bark_rules import peak_db

HERE = pathlib.Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

CAMERA = os.getenv("VOICE_CAMERA", "pasillo").strip().lower()
CAM_LABEL = {"pasillo": "Pasillo", "cam2": "Garage"}.get(CAMERA, CAMERA)
ALERTS = os.getenv("VOICE_ALERTS", "0").strip() == "1"
VOICE_CONF = float(os.getenv("VOICE_CONF", "0.35"))      # minimum voice score per window
VOICE_CONFIRM = int(os.getenv("VOICE_CONFIRM", "2"))     # consecutive windows (1 s apart)
VOICE_MIN_DB = float(os.getenv("VOICE_MIN_DB", "-55"))   # ignore anything fainter
NOISE_CONF = float(os.getenv("VOICE_NOISE_CONF", "0.30"))
ALERT_COOLDOWN = int(os.getenv("VOICE_ALERT_COOLDOWN", "60"))
FREEZE_TIMEOUT = 45
VENV_PY = pathlib.Path(os.getenv("VOICE_PYTHON") or pathlib.Path(
    os.getenv("LOCALAPPDATA", "")) / "greeniac-voz" / "venv" / "Scripts" / "python.exe")
TG_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "")

SR = 32000
SEC_BYTES = SR * 2
PRE_SECONDS = 3     # audio kept from before the voice was confirmed
QUIET_SECONDS = 3   # silence that closes an event
MAX_SECONDS = 15
_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
EVENT_DIR = HERE / (os.getenv("EVENT_DIR") or "events")
VOICE_DIR = EVENT_DIR / "voice"

VOICE_NAMES = {"speech", "male speech, man speaking", "female speech, woman speaking",
               "child speech, kid speaking", "conversation", "shout", "yell", "whispering"}
DOG_NAMES = {"dog", "bark", "bow-wow", "growling", "howl", "yip", "whimper (dog)"}
NOISE_NAMES = {"door", "slam", "knock", "sliding door", "walk, footsteps", "glass", "shatter",
               "keys jangling", "doorbell", "squeak", "thump, thud"}


class VoiceGate:
    """Decides when a run of windows is a voice event."""

    def __init__(self, conf: float, confirm: int, min_db: float) -> None:
        self.conf, self.confirm, self.min_db = conf, confirm, min_db
        self.streak = 0

    def is_voice(self, voice: float, dog: float, level: float) -> bool:
        return voice >= self.conf and voice > dog and level >= self.min_db

    def feed(self, voice: float, dog: float, level: float) -> bool:
        self.streak = self.streak + 1 if self.is_voice(voice, dog, level) else 0
        return self.streak >= self.confirm


class Classifier:
    """PANNs CNN14 reduced to the groups we care about."""

    def __init__(self) -> None:
        import torch
        from panns_inference import AudioTagging
        from panns_inference.config import labels
        torch.set_num_threads(2)
        self.model = AudioTagging(checkpoint_path=None, device="cpu")
        self.labels = labels
        low = [name.strip().lower() for name in labels]
        self.voice, self.dog, self.noise = (
            [i for i, name in enumerate(low) if name in group]
            for group in (VOICE_NAMES, DOG_NAMES, NOISE_NAMES))

    def __call__(self, pcm: bytes) -> tuple[float, float, float, str]:
        x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
        out = self.model.inference(x[None, :])[0][0]
        top = max(self.noise, key=lambda i: out[i])
        return (float(max(out[i] for i in self.voice)), float(max(out[i] for i in self.dog)),
                float(out[top]), self.labels[top])


def log(text: str) -> None:
    print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {text}", flush=True)


def transcribe(wav: pathlib.Path) -> str:
    """Text heard in the clip, or "" when nothing reliable came out."""
    if not VENV_PY.exists():
        return ""
    try:
        res = subprocess.run([str(VENV_PY), str(HERE / "voice_transcribe.py"), str(wav)],
                             capture_output=True, timeout=120, creationflags=_NOWIN)
        return json.loads(res.stdout.decode("utf-8")).get("text", "")
    except Exception as exc:  # noqa: BLE001 — the audio is still worth keeping
        log(f"transcripción falló: {type(exc).__name__}")
        return ""


def notify(wav: pathlib.Path, jpg: pathlib.Path | None, caption: str) -> None:
    api = f"https://api.telegram.org/bot{TG_TOKEN}"
    try:
        if jpg:
            with open(jpg, "rb") as fh:
                requests.post(f"{api}/sendPhoto", data={"chat_id": TG_CHAT, "caption": caption},
                              files={"photo": fh}, timeout=30)
        else:
            requests.post(f"{api}/sendMessage", data={"chat_id": TG_CHAT, "text": caption}, timeout=20)
        with open(wav, "rb") as fh:
            requests.post(f"{api}/sendAudio",
                          data={"chat_id": TG_CHAT, "title": f"Voz · {CAM_LABEL}",
                                "disable_notification": "true"},
                          files={"audio": (wav.name, fh, "audio/wav")}, timeout=30)
    except requests.RequestException as exc:
        log(f"Telegram falló: {type(exc).__name__}")


_last_alert = 0.0
_event_lock = threading.Lock()  # one transcription at a time


def finish_event(pcm: bytes, started: datetime.datetime, score: float) -> None:
    """Save, transcribe, log and (if enabled) send one voice event."""
    global _last_alert
    with _event_lock:
        ts = started.strftime("%Y-%m-%d_%H-%M-%S")
        wav = VOICE_DIR / f"voice_{CAMERA}_{ts}.wav"
        with wave.open(str(wav), "wb") as fh:
            fh.setnchannels(1)
            fh.setsampwidth(2)
            fh.setframerate(SR)
            fh.writeframes(pcm)
        jpg = None
        preview = EVENT_DIR / ("latest.jpg" if CAMERA == "garage" else f"latest_{CAMERA}.jpg")
        if preview.exists() and time.time() - preview.stat().st_mtime < 30:
            jpg = wav.with_suffix(".jpg")
            shutil.copyfile(preview, jpg)
        text = transcribe(wav)
        level = peak_db(pcm)
        with open(VOICE_DIR / "voice.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"camera": CAMERA, "ts": ts, "score": round(score, 3),
                                 "db": round(level, 1), "text": text}, ensure_ascii=False) + "\n")
        send = (ALERTS and TG_TOKEN and TG_CHAT and st.should_alert()
                and time.time() - _last_alert >= ALERT_COOLDOWN)
        log(f"VOZ {CAMERA} {ts} — score {score:.2f} · {level:.0f} dB · "
            f"{'ALERTA' if send else 'silencioso'}")
        if send:
            _last_alert = time.time()
            heard = f"«{text}»" if text else "No se entendió; escucha el audio."
            notify(wav, jpg, f"🗣️🚨 Voz dentro de la casa: {CAM_LABEL}\n{ts}\n{heard}")


def open_audio(url: str) -> subprocess.Popen:
    return subprocess.Popen(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp",
         "-timeout", "15000000", "-allowed_media_types", "audio", "-i", url,
         "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "pipe:1"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NOWIN)


def kill_tree(proc: subprocess.Popen) -> None:
    """ffmpeg may be a Chocolatey shim: kill its children too."""
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], creationflags=_NOWIN,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def listen(read, classify, on_event, on_audio=lambda: None) -> None:
    """Process audio from ``read(n)`` until it ends; calls on_event(pcm, started, score)."""
    gate = VoiceGate(VOICE_CONF, VOICE_CONFIRM, VOICE_MIN_DB)
    ring: collections.deque[bytes] = collections.deque(maxlen=PRE_SECONDS + VOICE_CONFIRM)
    event: list[bytes] = []
    started, best, quiet = datetime.datetime.now(), 0.0, 0
    beat, top_voice, top_db, last_noise = time.time(), 0.0, -120.0, 0.0
    while True:
        sec = b""
        while len(sec) < SEC_BYTES:
            part = read(SEC_BYTES - len(sec))
            if not part:
                if event:
                    on_event(b"".join(event), started, best)
                return
            sec += part
        on_audio()
        ring.append(sec)
        if len(ring) < 2:
            continue
        window = ring[-2] + ring[-1]
        voice, dog, noise, noise_name = classify(window)
        level = peak_db(window)
        top_voice, top_db = max(top_voice, voice), max(top_db, level)
        confirmed = gate.feed(voice, dog, level)
        if event:
            event.append(sec)
            best = max(best, voice)
            quiet = 0 if gate.is_voice(voice, dog, level) else quiet + 1
            if quiet >= QUIET_SECONDS or len(event) >= MAX_SECONDS:
                on_event(b"".join(event), started, best)
                event = []
        elif confirmed:
            event, started, best, quiet = list(ring), datetime.datetime.now(), voice, 0
        elif noise >= NOISE_CONF and noise > dog and time.time() - last_noise >= 10:
            last_noise = time.time()
            log(f"ruido {CAMERA} — {noise_name} {noise:.2f} · {level:.0f} dB")
        if time.time() - beat >= 60:
            log(f"vivo — máximos del minuto: voz {top_voice:.2f}, volumen {top_db:.0f} dB")
            beat, top_voice, top_db = time.time(), 0.0, -120.0


def main() -> None:
    os.chdir(HERE)
    guard = singleton.single_instance(47825)  # noqa: F841 — kept alive
    singleton.redirect_log(HERE / f"voice_{CAMERA}.log")
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    url = os.getenv(f"VOICE_RTSP_{CAMERA.upper()}") or os.environ[f"DETECT_RTSP_{CAMERA.upper()}"]
    log(f"--- detector de voz '{CAMERA}' arrancando (Telegram {'ON' if ALERTS else 'OFF'}) ---")
    classify = Classifier()
    ctx = {"proc": None, "last": time.time()}

    def watchdog() -> None:
        while True:
            time.sleep(5)
            if ctx["proc"] and time.time() - ctx["last"] > FREEZE_TIMEOUT:
                log("audio congelado → reiniciando")
                ctx["last"] = time.time()
                kill_tree(ctx["proc"])

    threading.Thread(target=watchdog, daemon=True).start()

    def on_event(*args) -> None:
        threading.Thread(target=finish_event, args=args, daemon=True).start()

    while True:
        proc = open_audio(url)
        ctx.update(proc=proc, last=time.time())
        try:
            listen(proc.stdout.read, classify, on_event, lambda: ctx.update(last=time.time()))
            log("audio cortado, reconectando")
        except Exception as exc:  # noqa: BLE001 — keep listening
            log(f"error, reconectando: {exc!r}")
        finally:
            ctx["proc"] = None
            kill_tree(proc)
            proc.stdout.close()
        time.sleep(5)


if __name__ == "__main__":
    main()
