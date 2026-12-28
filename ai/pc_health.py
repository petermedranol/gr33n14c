"""Salud de la PC: avisa por Telegram de reinicios inesperados y errores WHEA.

No es un servicio: lo lanza una tarea programada de Windows (cada hora y al iniciar
sesión), revisa los eventos nuevos del registro System y termina. Cada día, a las 7:00 o
en cuanto la PC esté encendida después, manda un resumen con el último reinicio y las
temperaturas, que además sirve de prueba de que la vigilancia sigue viva.

La temperatura del CPU no se incluye: leerla exige permisos de administrador.

El avance se guarda solo si Telegram aceptó el mensaje; sin internet, se reintenta en
la siguiente corrida.

Uso:  python pc_health.py [--dry-run] [--desde-cero] [--resumen]
"""

import argparse
import ctypes
import datetime as dt
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET

import psutil
import requests
from dotenv import load_dotenv

HERE = pathlib.Path(__file__).parent
DATA = pathlib.Path(os.environ["LOCALAPPDATA"]) / "greeniac-salud"
STATE = DATA / "estado.json"
LOG = DATA / "salud.log"

NS = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
QUERY = (
    "*[System[(Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=41)"
    " or (Provider[@Name='EventLog'] and EventID=6008)"
    " or Provider[@Name='Microsoft-Windows-WHEA-Logger']]]"
)
SAME_REBOOT = dt.timedelta(minutes=5)  # 41 y 6008 del mismo arranque
CORRECTED_EVERY = dt.timedelta(hours=24)
WEEK = dt.timedelta(days=7)
DAY = dt.timedelta(hours=24)
SUMMARY_HOUR = 7


def log(msg: str) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    if LOG.exists() and LOG.stat().st_size > 1_000_000:
        LOG.replace(LOG.with_suffix(".old"))
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")


def _run(cmd: list[str]) -> str:
    done = subprocess.run(cmd, capture_output=True, timeout=60, check=True,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    return done.stdout.decode("utf-8", errors="replace")


def _wevtutil(query: str, *extra: str) -> list[dict]:
    raw = _run(["wevtutil", "qe", "System", f"/q:{query}", "/f:xml", "/uni:false", *extra])
    return parse_events(raw)


def parse_events(raw: str) -> list[dict]:
    out = []
    for chunk in re.findall(r"<Event .*?</Event>", raw, flags=re.S):
        root = ET.fromstring(chunk)
        sys_ = root.find("e:System", NS)
        stamp = sys_.find("e:TimeCreated", NS).get("SystemTime")[:19]
        when = dt.datetime.fromisoformat(stamp).replace(tzinfo=dt.timezone.utc)
        data = {d.get("Name"): d.text for d in root.iterfind("e:EventData/e:Data", NS)}
        out.append({
            "rec": int(sys_.find("e:EventRecordID", NS).text),
            "id": int(sys_.find("e:EventID", NS).text),
            "whea": "WHEA" in sys_.find("e:Provider", NS).get("Name"),
            "level": int(sys_.find("e:Level", NS).text),
            "when": when.astimezone().replace(tzinfo=None),
            "bugcheck": int(data.get("BugcheckCode") or 0),
        })
    return sorted(out, key=lambda e: e["rec"])


def classify(events: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """(reinicios inesperados, WHEA graves, WHEA corregidos o informativos)."""
    reboots: list[dict] = []
    for e in events:
        if e["whea"]:
            continue
        if reboots and abs(e["when"] - reboots[-1]["when"]) <= SAME_REBOOT:
            reboots[-1]["bugcheck"] = reboots[-1]["bugcheck"] or e["bugcheck"]
        else:
            reboots.append(dict(e))
    whea = [e for e in events if e["whea"]]
    return (reboots, [e for e in whea if e["level"] in (1, 2)],
            [e for e in whea if e["level"] == 3])


def alert_text(reboots: list[dict], fatal: list[dict], corrected: int) -> str:
    lines = []
    for r in reboots[-5:]:
        line = f"• Reinicio inesperado: arrancó el {r['when']:%d/%m a las %H:%M}"
        if r["bugcheck"]:
            line += f" (pantallazo azul 0x{r['bugcheck']:X})"
        lines.append(line)
    if len(reboots) > 5:
        lines.append(f"• …y {len(reboots) - 5} reinicios más")
    if fatal:
        lines.append(f"• Errores WHEA graves: {len(fatal)} "
                     f"(último {fatal[-1]['when']:%d/%m %H:%M})")
    if corrected:
        lines.append(f"• Errores WHEA corregidos (sin reinicio): {corrected}")
    if not lines:
        return ""
    if reboots and not fatal:
        lines.append("Sin WHEA grave: pudo ser un corte de luz o un congelamiento.")
    return "🖥️ Salud de la PC\n" + "\n".join(lines)


def gpu_status() -> tuple[int, float] | None:
    """(°C, W) de la GPU."""
    try:
        out = _run(["nvidia-smi", "--query-gpu=temperature.gpu,power.draw",
                    "--format=csv,noheader,nounits"]).split(",")
        return int(out[0]), float(out[1])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def ssd_temp() -> int | None:
    """°C del disco 0 con IOCTL_STORAGE_QUERY_PROPERTY (no necesita administrador)."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                ctypes.c_void_p]
    k32.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                    ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                    ctypes.c_void_p, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.CreateFileW(r"\\.\PhysicalDrive0", 0, 3, None, 3, 0, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return None
    try:
        ask = struct.pack("<III", 52, 0, 0)  # StorageDeviceTemperatureProperty
        buf = ctypes.create_string_buffer(512)
        got = ctypes.c_uint32()
        if not k32.DeviceIoControl(handle, 0x2D1400, ask, len(ask), buf, len(buf),
                                   ctypes.byref(got), None) or got.value < 28:
            return None
        temp = struct.unpack_from("<h", buf.raw, 26)[0]
        return temp if 0 < temp < 120 else None
    finally:
        k32.CloseHandle(handle)


def take_sample(now: dt.datetime) -> dict:
    gpu = gpu_status()
    return {"hora": now.isoformat(timespec="seconds"), "gpu": gpu and gpu[0],
            "watts": gpu and gpu[1], "ssd": ssd_temp()}


def _temp_line(label: str, key: str, samples: list[dict]) -> str:
    current = samples[-1][key] if samples else None
    if current is None:
        return f"• {label}: no se pudo leer"
    top = max(s[key] for s in samples if s[key] is not None)
    return f"• {label}: {current} °C (máx. registrada 24 h: {top} °C)"


def summary_text(last_fault: str | None, events: list[dict], samples: list[dict],
                 now: dt.datetime) -> str:
    kernel = ctypes.windll.kernel32
    kernel.GetTickCount64.restype = ctypes.c_uint64
    up = dt.timedelta(milliseconds=kernel.GetTickCount64())
    boot = now - up
    crashed = any(abs(r["when"] - boot) <= SAME_REBOOT for r in classify(events)[0])
    reboots, fatal, corrected = classify([e for e in events if now - e["when"] <= WEEK])
    bad = crashed and up <= DAY or any(now - e["when"] <= DAY for e in fatal)
    lines = [
        f"🖥️ Salud de la PC — {now:%d/%m/%Y}",
        "⚠️ Hubo una falla en las últimas 24 h" if bad else "✅ Sin fallas en las últimas 24 h",
        "",
        f"• Último reinicio: {boot:%d/%m %H:%M} ({'⚠️ inesperado' if crashed else 'normal'})",
        f"• Encendida desde hace {up.days} d {up.seconds // 3600} h",
    ]
    if last_fault:
        when = dt.datetime.fromisoformat(last_fault)
        lines.append(f"• Última falla: {when:%d/%m/%Y} (hace {(now - when).days} días)")
    lines += [
        f"• Últimos 7 días: {len(reboots)} reinicios inesperados, "
        f"{len(fatal)} WHEA graves, {len(corrected)} corregidos",
        "",
        _temp_line("GPU", "gpu", samples),
        _temp_line("SSD", "ssd", samples),
    ]
    if samples and samples[-1]["watts"] is not None:
        lines.append(f"• Consumo de la GPU: {samples[-1]['watts']:.0f} W")
    lines.append(f"• Uso ahora: CPU {psutil.cpu_percent(interval=2):.0f} %, "
                 f"RAM {psutil.virtual_memory().percent:.0f} %")
    try:
        disks = _run(["powershell", "-NoProfile", "-Command",
                      "Get-PhysicalDisk | ForEach-Object { $_.HealthStatus }"]).split()
        ok = bool(disks) and all(d == "Healthy" for d in disks)
        disk = "sano" if ok else "⚠️ revisar: " + ", ".join(disks)
    except (OSError, subprocess.SubprocessError):
        disk = "no se pudo revisar"
    free = shutil.disk_usage("C:/").free / 1e9
    lines.append(f"• Disco: {disk}, {free:.0f} GB libres")
    return "\n".join(lines)


def send(text: str) -> bool:
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage",
            data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text}, timeout=20)
    except (requests.RequestException, KeyError) as exc:
        log(f"Telegram falló: {type(exc).__name__}")  # sin detalle: la URL lleva el token
        return False
    log(f"Telegram HTTP {resp.status_code}")
    return resp.ok


def check(state: dict, events: list[dict], newest: int, now: dt.datetime, sender,
          force_summary: bool = False) -> dict:
    """Procesa lo nuevo y devuelve el estado siguiente (sin avanzar si falló el envío)."""
    state = dict(state)
    last = state.get("ultimo_registro", 0)
    if newest < last:  # vaciaron el registro y la numeración empezó de nuevo
        last = 0
    fresh = [e for e in events if e["rec"] > last]
    reboots, fatal, corrected = classify(fresh)

    pending = state.get("corregidos_pendientes", 0) + len(corrected)
    prev = state.get("ultimo_aviso_corregidos")
    due = not prev or now - dt.datetime.fromisoformat(prev) >= CORRECTED_EVERY
    report = pending if (due or reboots or fatal) else 0

    text = alert_text(reboots, fatal, report)
    if not text or sender(text):
        state["ultimo_registro"] = newest
        state["corregidos_pendientes"] = pending - report
        if report:
            state["ultimo_aviso_corregidos"] = now.isoformat(timespec="seconds")

    faults = classify(events)
    times = [e["when"].isoformat() for e in faults[0] + faults[1]]
    if times:
        state["ultimo_fallo"] = max([*times, state.get("ultimo_fallo") or ""])

    samples = [s for s in state.get("muestras", [])
               if now - dt.datetime.fromisoformat(s["hora"]) <= DAY]
    samples.append(take_sample(now))
    state["muestras"] = samples

    prev = state.get("ultimo_resumen")
    due = not prev or dt.datetime.fromisoformat(prev).date() < now.date()
    if force_summary or (due and now.hour >= SUMMARY_HOUR):
        if sender(summary_text(state.get("ultimo_fallo"), events, samples, now)):
            state["ultimo_resumen"] = now.isoformat(timespec="seconds")
    return state


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="muestra, no envía ni guarda")
    ap.add_argument("--desde-cero", action="store_true", help="trata todo como nuevo")
    ap.add_argument("--resumen", action="store_true", help="fuerza el resumen diario")
    args = ap.parse_args()
    load_dotenv(HERE / ".env")

    # El último registro se lee antes que los eventos: lo que llegue en medio se
    # repetiría como mucho, nunca se perdería.
    newest = _wevtutil("*", "/c:1", "/rd:true")[0]["rec"]
    events = [e for e in _wevtutil(QUERY) if e["rec"] <= newest]
    if args.desde_cero:
        state = {}
    elif STATE.exists():
        state = json.loads(STATE.read_text(encoding="utf-8"))
    else:
        state = {"ultimo_registro": newest}  # primera vez: lo anterior ya se conoce

    def show(text: str) -> bool:
        print(text, end="\n\n")
        return True

    new = check(state, events, newest, dt.datetime.now(),
                show if args.dry_run else send, args.resumen)
    if args.dry_run:
        return
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(new, indent=1), encoding="utf-8")
    tmp.replace(STATE)
    log(f"revisado hasta el registro {new.get('ultimo_registro')}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 — con pythonw nadie vería el error
        log(f"ERROR {type(exc).__name__}: {exc}")
        raise
