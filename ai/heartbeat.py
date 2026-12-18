"""Greeniac PC heartbeat — dead man's switch service.

Runs on the PC side. Every HEARTBEAT_INTERVAL seconds it posts a JSON payload to
the Pi backend (/api/cctv/pc/heartbeat) reporting the age of each detector's log
file (seconds since last write). The Pi's pc_watchdog then alerts via Telegram if:
  - this heartbeat stops arriving (PC is down / off network), or
  - a specific detector's log age exceeds the threshold (frozen process whose log
    stopped updating even though the process nominally exists).

Using log mtime rather than process existence is intentional: a hung ffmpeg pipe
keeps the Python detector process alive but no frames are analysed, so the log
stops getting new lines. Only an updating log means real work is happening.

Config is read from ai/.env. Run:  python heartbeat.py
"""

import datetime
import os
import pathlib
import time

import requests
from dotenv import load_dotenv

import singleton

HERE = pathlib.Path(__file__).parent
load_dotenv(HERE / ".env")
os.chdir(HERE)

_guard = singleton.single_instance(47819)  # noqa: F841 — keep the lock for process life
# ports used: 47810 tray, 47811 detect garage, 47814 transcoder, 47816 detect patio,
# 47818 xmeye321, 47819 heartbeat
singleton.redirect_log(HERE / "heartbeat.log")

# ── Config ────────────────────────────────────────────────────────────────────

PI_EVENTS_URL = os.getenv("PI_EVENTS_URL", "")
_hb_url = os.getenv("PI_HEARTBEAT_URL", "").strip()
if not _hb_url and PI_EVENTS_URL:
    # Derive the heartbeat URL from the events URL so a single setting covers both.
    _hb_url = PI_EVENTS_URL.replace("/events/ingest", "/pc/heartbeat")
PI_HEARTBEAT_URL: str = _hb_url

PI_INGEST_TOKEN: str = os.getenv("PI_INGEST_TOKEN", "")
HEARTBEAT_INTERVAL: int = int(os.getenv("HEARTBEAT_INTERVAL", "60"))
# Space/comma-separated log file names (relative to the ai/ folder) to report.
HEARTBEAT_LOGS: str = os.getenv("HEARTBEAT_LOGS", "detector.log detector_patiopapas.log")

# ── Log-name → detector key mapping ──────────────────────────────────────────

def _log_to_key(log_name: str) -> str:
    """Map a log filename to its detector key.

    Rules:
      detector.log             → "garage"  (the original single-camera detector)
      detector_<cam>.log       → "<cam>"   (extra cameras, e.g. detector_patiopapas.log)
      anything else            → stem of the filename (best-effort)
    """
    stem = pathlib.Path(log_name).stem  # e.g. "detector_patiopapas"
    if stem == "detector":
        return "garage"
    if stem.startswith("detector_"):
        return stem[len("detector_"):]
    return stem


def _build_detector_ages(log_names: list[str]) -> dict[str, float]:
    """Return {detector_key: age_seconds} for every log in the list.

    If a log file does not exist the age is set to 99999 (effectively "very stale")
    so the Pi watchdog can alert on a missing log just like a frozen one.
    """
    now = time.time()
    result: dict[str, float] = {}
    for name in log_names:
        key = _log_to_key(name)
        log_path = HERE / name
        try:
            mtime = log_path.stat().st_mtime
            age = now - mtime
        except OSError:
            age = 99999.0  # log missing → treat as very stale
        result[key] = round(age, 1)
    return result


# ── Main loop ─────────────────────────────────────────────────────────────────

def main() -> None:
    log_names = [n.strip() for n in HEARTBEAT_LOGS.replace(",", " ").split() if n.strip()]

    if not PI_HEARTBEAT_URL:
        print(
            "[heartbeat] PI_HEARTBEAT_URL no configurado (ni PI_EVENTS_URL para derivarlo). "
            "Saliendo.",
            flush=True,
        )
        return

    print(f"[heartbeat] iniciando → {PI_HEARTBEAT_URL} cada {HEARTBEAT_INTERVAL}s", flush=True)
    print(f"[heartbeat] logs monitoreados: {log_names}", flush=True)

    while True:
        try:
            detectors = _build_detector_ages(log_names)
            ts_str = datetime.datetime.now().strftime("%H:%M:%S")
            resp = requests.post(
                PI_HEARTBEAT_URL,
                json={"detectors": detectors},
                headers={"X-Ingest-Token": PI_INGEST_TOKEN},
                timeout=10,
            )
            print(
                f"[{ts_str}] latido enviado det={detectors} → HTTP {resp.status_code}",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001 — a failed POST must never kill the loop
            ts_str = datetime.datetime.now().strftime("%H:%M:%S")
            print(f"[{ts_str}] error enviando latido: {exc}", flush=True)

        time.sleep(HEARTBEAT_INTERVAL)


if __name__ == "__main__":
    main()
