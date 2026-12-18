"""Backfill face embeddings for historical detection events.

Scans ai/events/person_<camera>_<ts>.jpg files from the last BACKFILL_DAYS days,
computes a face embedding for each using faces.embed_primary(), and POSTs it to
the Pi's /api/cctv/events/embedding endpoint so the backend can store it and use
it for identity suggestion.

Usage:
    python backfill_embeddings.py

Config from ai/.env:
    BACKFILL_DAYS      — how many days back to scan (default 30)
    PI_EVENTS_URL      — used to derive the embedding endpoint URL
    PI_INGEST_TOKEN    — shared secret (X-Ingest-Token header)
"""

import os
import pathlib
import re
import sys
import urllib.request
import urllib.error
import json
from datetime import datetime, timedelta

import cv2
from dotenv import load_dotenv

_HERE = pathlib.Path(__file__).resolve().parent
load_dotenv(_HERE / ".env")

import faces  # noqa: E402  (must come after load_dotenv)

# ── Config ────────────────────────────────────────────────────────────────────
BACKFILL_DAYS = int(os.getenv("BACKFILL_DAYS", "30"))
EVENT_DIR = pathlib.Path(os.getenv("EVENT_DIR") or _HERE / "events")

_PI_EVENTS_URL = os.getenv("PI_EVENTS_URL", "")
_EMBEDDING_URL = _PI_EVENTS_URL.replace("/events/ingest", "/events/embedding") if _PI_EVENTS_URL else ""
PI_INGEST_TOKEN = os.getenv("PI_INGEST_TOKEN", "")

# Filename pattern: person_<camera>_<YYYY-MM-DD_HH-MM-SS>.jpg
_FNAME_RE = re.compile(r"^person_(?P<camera>[a-z0-9]+)_(?P<ts>\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\.jpg$")


def _post_embedding(camera: str, ts: str, embedding_b64: str,
                    faces_list: list | None = None) -> bool:
    """POST {camera, ts, embedding, faces} to /events/embedding. Returns True on success.

    faces_list: optional list of {embedding (b64), bbox:[x1,y1,x2,y2]} dicts for
    all detected faces (Phase 2 multi-face support). Falls back gracefully when the
    Pi backend does not yet support the faces field.
    """
    if not _EMBEDDING_URL or not PI_INGEST_TOKEN:
        return False
    body: dict = {"camera": camera, "ts": ts, "embedding": embedding_b64}
    if faces_list:
        body["faces"] = json.dumps(faces_list)
    payload = json.dumps(body).encode()
    req = urllib.request.Request(
        _EMBEDDING_URL,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Ingest-Token": PI_INGEST_TOKEN,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read())
            return bool(result.get("matched"))
    except Exception as exc:  # noqa: BLE001
        print(f"  POST error: {exc}", flush=True)
        return False


def main() -> None:
    if not EVENT_DIR.is_dir():
        print(f"EVENT_DIR no encontrado: {EVENT_DIR}", flush=True)
        sys.exit(1)

    cutoff = datetime.now() - timedelta(days=BACKFILL_DAYS)
    print(f"Backfill: últimos {BACKFILL_DAYS} días (desde {cutoff:%Y-%m-%d})", flush=True)
    print(f"Directorio: {EVENT_DIR}", flush=True)
    if not _EMBEDDING_URL:
        print("ADVERTENCIA: PI_EVENTS_URL no configurado — solo se calcularán los embeddings (no se enviarán).",
              flush=True)

    total = 0
    no_face = 0
    matched = 0
    errors = 0

    for entry in sorted(EVENT_DIR.iterdir()):
        if not entry.is_file():
            continue
        m = _FNAME_RE.match(entry.name)
        if not m:
            continue
        try:
            ts_dt = datetime.strptime(m.group("ts"), "%Y-%m-%d_%H-%M-%S")
        except ValueError:
            continue
        if ts_dt < cutoff:
            continue

        total += 1
        camera = m.group("camera")
        ts = m.group("ts")

        frame = cv2.imread(str(entry))
        if frame is None:
            errors += 1
            print(f"  ERROR leyendo {entry.name}", flush=True)
            continue

        faces_list = faces.embed_all(frame)
        if not faces_list:
            no_face += 1
            print(f"  sin cara: {entry.name}", flush=True)
            continue

        # Primary embedding = largest face (index 0), kept for backward compat.
        emb_b64 = faces_list[0]["embedding"]
        ok = _post_embedding(camera, ts, emb_b64, faces_list=faces_list)
        if ok:
            matched += 1
            print(f"  OK adjuntado: {entry.name}", flush=True)
        else:
            # May be "matched: false" (event not in DB) or a network error (already printed).
            print(f"  no adjuntado (evento no en BD o red): {entry.name}", flush=True)

    print(
        f"\nResumen: {total} archivos escaneados, "
        f"{matched} adjuntados al Pi, "
        f"{no_face} sin cara, "
        f"{errors} errores de lectura.",
        flush=True,
    )


if __name__ == "__main__":
    main()
