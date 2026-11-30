"""One-shot importer: JSONL event/bark logs → PostgreSQL index tables.

Run ONCE on the Pi after applying the ``cctv index tables`` migration, to carry the
recent detection/bark history from the old append-only logs into the new
``cctv_detection_events`` / ``cctv_bark_events`` tables. It:

  1. reads ``<CCTV_EVENTS_DIR>/events.jsonl`` and ``<CCTV_EVENTS_DIR>/bark/bark.jsonl``,
  2. inserts a row per entry (skipping any (camera, ts) already in the table),
  3. re-encodes each referenced image through ``save_image_variants`` so old 4K
     snapshots become 720p + get a 150px thumb (``--no-reencode`` to skip),
  4. renames the JSONL files to ``*.imported`` so they are never double-imported.

Recordings are NOT imported here — the reconciler fills ``cctv_recordings`` from disk.

Usage (from the backend dir, with the venv active):
    python -m scripts.import_cctv_jsonl            # import + re-encode images
    python -m scripts.import_cctv_jsonl --no-reencode
    python -m scripts.import_cctv_jsonl --dry-run  # report only, no writes
"""

import argparse
import asyncio
import json
import os
import sys

# Make ``app`` importable when run as a plain script (python scripts/import_cctv_jsonl.py)
_BACKEND_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from sqlalchemy import select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models.cctv import BarkEvent, DetectionEvent  # noqa: E402
from app.routers.cctv import _parse_seg_ts, save_image_variants  # noqa: E402


def _reencode(full_path: str, thumb_path: str) -> bool:
    """Re-encode an existing on-disk image in place to full(720p)+thumb(150px)."""
    try:
        with open(full_path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return False
    return save_image_variants(raw, full_path, thumb_path)


async def import_events(db, events_dir: str, reencode: bool, dry: bool) -> int:
    log_path = os.path.join(events_dir, "events.jsonl")
    if not os.path.isfile(log_path):
        print(f"  events.jsonl no encontrado ({log_path}) — omitido")
        return 0
    rows = await db.execute(select(DetectionEvent.camera, DetectionEvent.ts))
    seen = set(rows.all())
    thumbs_dir = os.path.join(events_dir, "thumbs")
    added = 0
    with open(log_path, encoding="utf-8") as fh:
        for line in fh:
            try:
                e = json.loads(line)
                cam, ts = e.get("camera", "garage"), e["ts"]
            except Exception:  # noqa: BLE001
                continue
            if (cam, ts) in seen:
                continue
            seen.add((cam, ts))
            name = e.get("file") or f"{cam}_{ts}.jpg"
            has_thumb = False
            if reencode and not dry:
                has_thumb = _reencode(
                    os.path.join(events_dir, name), os.path.join(thumbs_dir, name)
                )
            if not dry:
                db.add(DetectionEvent(
                    camera=cam, ts=ts, start=_parse_seg_ts(ts),
                    count=int(e.get("count", 1)), file=name, has_thumb=has_thumb,
                ))
            added += 1
    if not dry:
        await db.commit()
        os.replace(log_path, log_path + ".imported")
    print(f"  eventos de persona importados: {added}")
    return added


async def import_barks(db, events_dir: str, reencode: bool, dry: bool) -> int:
    bark_dir = os.path.join(events_dir, "bark")
    log_path = os.path.join(bark_dir, "bark.jsonl")
    if not os.path.isfile(log_path):
        print(f"  bark.jsonl no encontrado ({log_path}) — omitido")
        return 0
    rows = await db.execute(select(BarkEvent.camera, BarkEvent.ts))
    seen = set(rows.all())
    thumbs_dir = os.path.join(bark_dir, "thumbs")
    added = 0
    with open(log_path, encoding="utf-8") as fh:
        for line in fh:
            try:
                e = json.loads(line)
                cam, ts = e.get("camera", "garage"), e["ts"]
            except Exception:  # noqa: BLE001
                continue
            if (cam, ts) in seen:
                continue
            seen.add((cam, ts))
            img = e.get("img", "") or ""
            has_thumb = False
            if img and reencode and not dry:
                has_thumb = _reencode(
                    os.path.join(bark_dir, img), os.path.join(thumbs_dir, img)
                )
            if not dry:
                db.add(BarkEvent(
                    camera=cam, ts=ts, start=_parse_seg_ts(ts),
                    score=round(float(e.get("score", 0.0)), 3), person=int(e.get("person", 0)),
                    file=e.get("file") or f"bark_{cam}_{ts}.wav", img=img, has_thumb=has_thumb,
                ))
            added += 1
    if not dry:
        await db.commit()
        os.replace(log_path, log_path + ".imported")
    print(f"  ladridos importados: {added}")
    return added


async def main() -> None:
    ap = argparse.ArgumentParser(description="Importa events.jsonl / bark.jsonl a PostgreSQL.")
    ap.add_argument("--no-reencode", action="store_true", help="No re-codificar imágenes a 720p+thumb")
    ap.add_argument("--dry-run", action="store_true", help="Solo reportar, sin escribir")
    args = ap.parse_args()
    reencode = not args.no_reencode

    events_dir = settings.CCTV_EVENTS_DIR
    print(f"Importando desde {events_dir} (reencode={reencode}, dry_run={args.dry_run})")
    async with AsyncSessionLocal() as db:
        await import_events(db, events_dir, reencode, args.dry_run)
        await import_barks(db, events_dir, reencode, args.dry_run)
    print("Listo.")


if __name__ == "__main__":
    asyncio.run(main())
