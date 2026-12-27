"""Greeniac Telegram bot: interactive commands for the Garage camera.

Long-polls Telegram for commands and answers them. Shares state with the detector
through ai/state.json (arm/disarm, alert schedule, last event).

Commands:
  /foto               live snapshot of every camera
  /ultimo             last detection photo
  /estado             current state
  /armar /desarmar    enable / silence alerts
  /horario HH:MM HH:MM  set the window during which alerts fire
"""

import json
import os
import pathlib
import subprocess
import time

import requests
from dotenv import load_dotenv

import singleton
import state as st

load_dotenv(pathlib.Path(__file__).with_name(".env"))
TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT = os.environ["TELEGRAM_CHAT_ID"]
RTSP = os.environ["RTSP_URL"]
API = f"https://api.telegram.org/bot{TOKEN}"
EVENT_DIR = pathlib.Path(os.getenv("EVENT_DIR") or pathlib.Path(__file__).with_name("events"))
DEFAULT_BARK_ALERT_CONF = float(os.getenv("BARK_ALERT_CONF", "0.65"))

HELP = (
    "Comandos de Greeniac 🌱\n"
    "/foto — imagen en vivo de todas las cámaras\n"
    "/ultimo — última persona detectada\n"
    "/estado — estado actual\n"
    "/armar — activar alertas\n"
    "/desarmar — silenciar alertas\n"
    "/ladridos on|off|0.65 — activar/silenciar o cambiar umbral de ladridos\n"
    "/horario HH:MM HH:MM — ventana de alertas (ej. /horario 20:00 07:00)"
)


def send_message(text: str) -> None:
    try:
        requests.post(f"{API}/sendMessage", data={"chat_id": CHAT, "text": text}, timeout=20)
    except Exception as exc:
        print("sendMessage error:", exc, flush=True)


def send_photo(path: str, caption: str = "") -> None:
    try:
        with open(path, "rb") as fh:
            requests.post(f"{API}/sendPhoto", data={"chat_id": CHAT, "caption": caption},
                          files={"photo": fh}, timeout=60)
    except Exception as exc:
        print("sendPhoto error:", exc, flush=True)


# Preview file each person detector refreshes every ~2 s, with its visible name.
CAMERAS = [
    ("Rasmus", "latest.jpg"),
    ("Garage", "latest_cam2.jpg"),
    ("Pasillo", "latest_pasillo.jpg"),
    ("Patio Papás", "latest_patiopapas.jpg"),
    ("Patio Papás 2", "latest_cam1.jpg"),
]
# The Raspberry's own CSI camera is captured on demand by the backend.
_PI_EVENTS_URL = os.getenv("PI_EVENTS_URL", "")
PI_PHOTO_URL = os.getenv("PI_PHOTO_URL") or (
    _PI_EVENTS_URL.split("/api/")[0] + "/api/camera/photo" if "/api/" in _PI_EVENTS_URL else "")
PREVIEW_MAX_AGE = 15  # seconds; older means the camera or its detector is down


def read_preview(path: pathlib.Path) -> bytes | None:
    """Return a fresh, complete JPEG (the detector may be rewriting it right now)."""
    for _ in range(4):
        try:
            if time.time() - path.stat().st_mtime <= PREVIEW_MAX_AGE:
                data = path.read_bytes()
                if data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"):
                    return data
        except OSError:
            pass
        time.sleep(0.3)
    return None


def pi_photo() -> bytes | None:
    """Ask the Raspberry for a picture from its own camera (Pecera)."""
    try:
        resp = requests.get(PI_PHOTO_URL, timeout=20)
        if resp.ok and resp.content.startswith(b"\xff\xd8"):
            return resp.content
        print("pi_photo error:", resp.status_code, flush=True)
    except requests.RequestException as exc:
        print("pi_photo error:", type(exc).__name__, flush=True)
    return None


def send_all_cameras() -> None:
    """Send one album with every live camera and name the ones without a picture."""
    shots: list[tuple[str, bytes]] = []
    missing: list[str] = []
    for label, name in CAMERAS:
        data = read_preview(EVENT_DIR / name)
        if data is None and name == "latest.jpg":
            path = snapshot()  # Rasmus can also be opened directly
            data = path.read_bytes() if path else None
        if data:
            shots.append((label, data))
        else:
            missing.append(label)
    if PI_PHOTO_URL:
        data = pi_photo()
        if data:
            shots.append(("Pecera", data))
        else:
            missing.append("Pecera")

    sent = False
    if len(shots) >= 2:  # Telegram albums need 2-10 items
        media = [{"type": "photo", "media": f"attach://p{i}", "caption": f"{label} · en vivo"}
                 for i, (label, _) in enumerate(shots)]
        files = {f"p{i}": (f"p{i}.jpg", data, "image/jpeg") for i, (_, data) in enumerate(shots)}
        try:
            resp = requests.post(f"{API}/sendMediaGroup",
                                 data={"chat_id": CHAT, "media": json.dumps(media)},
                                 files=files, timeout=60)
            sent = resp.ok
            if not sent:
                print("sendMediaGroup error:", resp.status_code, resp.text[:200], flush=True)
        except requests.RequestException as exc:
            print("sendMediaGroup error:", type(exc).__name__, flush=True)
    if not sent:
        for label, data in shots:
            try:
                requests.post(f"{API}/sendPhoto",
                              data={"chat_id": CHAT, "caption": f"{label} · en vivo"},
                              files={"photo": ("foto.jpg", data, "image/jpeg")}, timeout=60)
            except requests.RequestException as exc:
                print("sendPhoto error:", type(exc).__name__, flush=True)
    if missing:
        send_message("⚠️ Sin imagen en vivo: " + ", ".join(missing))


def snapshot() -> pathlib.Path | None:
    """Return a live frame. Prefer the detector's latest frame (no extra camera
    connection); only if it's missing/stale open the camera directly."""
    import time as _t

    EVENT_DIR.mkdir(parents=True, exist_ok=True)
    latest = EVENT_DIR / "latest.jpg"
    if latest.exists() and (_t.time() - latest.stat().st_mtime) < 10:
        return latest

    # Fallback: the detector isn't running — grab it ourselves.
    out = EVENT_DIR / "_snap.jpg"
    cmd = [
        "ffmpeg", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp",
        "-i", RTSP, "-frames:v", "1", "-q:v", "4", "-vf", "scale=1280:-2",
        "-y", str(out),
    ]
    try:
        subprocess.run(cmd, timeout=30, check=False)
    except Exception as exc:
        print("snapshot error:", exc, flush=True)
    return out if out.exists() else None


def _valid_time(t: str) -> bool:
    try:
        h, m = t.split(":")
        return 0 <= int(h) < 24 and 0 <= int(m) < 60
    except Exception:
        return False


def handle(text: str) -> None:
    cmd = text.strip().split()[0].lower().lstrip("/").split("@")[0]
    if cmd in ("start", "ayuda", "help"):
        send_message(HELP)
    elif cmd == "foto":
        send_message("📸 Tomando fotos…")
        send_all_cameras()
    elif cmd == "ultimo":
        s = st.load()
        last = s.get("last_event")
        if last and pathlib.Path(last).exists():
            send_photo(last, f"Última detección · {s.get('last_event_ts', '')}")
        else:
            send_message("Aún no hay detecciones registradas.")
    elif cmd == "estado":
        s = st.load()
        thr = s.get("bark_threshold")
        thr_val = float(thr) if thr is not None else DEFAULT_BARK_ALERT_CONF
        bark_st = "🟢 ACTIVOS" if s.get("bark_alerts", True) else "🔕 SILENCIADOS"
        send_message(
            ("🟢 ARMADO" if s["armed"] else "🔴 DESARMADO")
            + f"\nVentana de alertas: {s['from']}–{s['to']}"
            + f"\n🐕 Ladridos: {bark_st} (umbral {thr_val:.2f})"
            + f"\nÚltima detección: {s.get('last_event_ts') or '—'}"
        )
    elif cmd == "ladridos":
        parts = text.split()
        if len(parts) == 1:
            s = st.load()
            new_val = not bool(s.get("bark_alerts", True))
            st.update(bark_alerts=new_val)
            send_message("🐕 Alertas de ladridos ACTIVADAS." if new_val else "🔕 Alertas de ladridos SILENCIADAS.")
        else:
            arg = parts[1].lower()
            if arg in ("on", "si", "sí", "activar", "armar", "1"):
                st.update(bark_alerts=True)
                send_message("🐕 Alertas de ladridos ACTIVADAS.")
            elif arg in ("off", "no", "silenciar", "desarmar", "0"):
                st.update(bark_alerts=False)
                send_message("🔕 Alertas de ladridos SILENCIADAS.")
            else:
                try:
                    val = float(arg.replace(",", "."))
                    if 0.15 <= val <= 0.99:
                        st.update(bark_threshold=round(val, 2), bark_alerts=True)
                        send_message(f"🐕 Umbral de alertas de ladridos ajustado a {val:.2f} (alertas activas).")
                    else:
                        send_message("El umbral debe estar entre 0.15 y 0.99 (ej. /ladridos 0.55).")
                except ValueError:
                    send_message("Uso: /ladridos on | /ladridos off | /ladridos 0.65")
    elif cmd == "armar":
        st.update(armed=True)
        send_message("🟢 Alertas ACTIVADAS.")
    elif cmd == "desarmar":
        st.update(armed=False)
        send_message("🔴 Alertas SILENCIADAS. (El detector sigue grabando eventos.)")
    elif cmd == "horario":
        parts = text.split()
        if len(parts) == 3 and _valid_time(parts[1]) and _valid_time(parts[2]):
            st.update(**{"from": parts[1], "to": parts[2]})
            send_message(f"⏰ Ventana de alertas: {parts[1]}–{parts[2]}")
        else:
            send_message("Uso: /horario HH:MM HH:MM  (ej. /horario 20:00 07:00)")
    else:
        send_message("No entendí ese comando.\n\n" + HELP)


OFFSET_FILE = pathlib.Path(__file__).with_name("offset.txt")


def _load_offset():
    try:
        return int(OFFSET_FILE.read_text())
    except Exception:
        return None


def _save_offset(value: int) -> None:
    try:
        OFFSET_FILE.write_text(str(value))
    except Exception:
        pass


def main() -> None:
    os.chdir(pathlib.Path(__file__).resolve().parent)  # cwd = ai/ (any launcher)
    guard = singleton.single_instance(47812)  # noqa: F841  (kept alive)
    singleton.redirect_log(pathlib.Path(__file__).with_name("bot.log"))
    print("Bot escuchando comandos…", flush=True)
    send_message("🤖 Bot Greeniac en línea. Escribe /ayuda para ver los comandos.")
    offset = _load_offset()
    while True:
        try:
            resp = requests.get(
                f"{API}/getUpdates",
                params={"offset": offset, "timeout": 30},
                timeout=40,
            ).json()
            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                _save_offset(offset)  # ack so restarts don't reprocess
                try:
                    msg = upd.get("message") or {}
                    if str(msg.get("chat", {}).get("id")) != str(CHAT):
                        continue  # ignore anyone who is not the owner
                    text = msg.get("text", "")
                    if text:
                        print("cmd:", text, flush=True)
                        handle(text)
                except Exception as exc:  # a bad command must never kill the bot
                    print("handle error:", exc, flush=True)
        except Exception as exc:
            print("bot error:", exc, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
