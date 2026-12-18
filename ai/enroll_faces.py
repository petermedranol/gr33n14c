"""Enroll known faces into the Greeniac face-recognition database.

For each sub-folder in FACE_DIR (each folder name = person name), reads every
.jpg/.jpeg/.png image, detects the largest/most-confident face, and saves its
embedding to FACE_DB (NPZ format).

Usage:
    .venv\\Scripts\\python.exe enroll_faces.py

After running, restart or just leave detect.py running — it auto-reloads the
database when the file mtime changes.
"""

import pathlib
import sys

import cv2
import numpy as np

# Import config and the lazy model loader from our own module.
import faces
from faces import FACE_DB, FACE_DIR, _get_app

SUPPORTED = {".jpg", ".jpeg", ".png"}


def enroll_all() -> None:
    """Walk FACE_DIR, extract embeddings, and write FACE_DB."""
    if not FACE_DIR.exists() or not any(FACE_DIR.iterdir()):
        print(f"[enroll] FACE_DIR '{FACE_DIR}' no existe o está vacío.")
        print("  Crea una subcarpeta por persona (ej. faces/Pedro/) y agrega 3-5 fotos.")
        sys.exit(1)

    app = _get_app()
    if app is None:
        print("[enroll] ERROR: no se pudo cargar el modelo InsightFace. Abortando.")
        sys.exit(1)

    all_embeddings: list[np.ndarray] = []
    all_names: list[str] = []

    total_used = 0
    total_skipped = 0

    for person_dir in sorted(FACE_DIR.iterdir()):
        if not person_dir.is_dir():
            continue
        name = person_dir.name
        images = [p for p in sorted(person_dir.iterdir())
                  if p.suffix.lower() in SUPPORTED]
        if not images:
            print(f"  {name}: sin imágenes válidas, omitido.")
            continue

        used = 0
        skipped = 0
        for img_path in images:
            img = cv2.imread(str(img_path))
            if img is None:
                print(f"    {img_path.name}: no se pudo leer, omitido.")
                skipped += 1
                continue

            detected = app.get(img)
            if not detected:
                print(f"    {img_path.name}: sin cara detectada, omitido.")
                skipped += 1
                continue

            # Pick the most confident (highest det_score) face in the photo.
            best = max(detected, key=lambda f: float(f.det_score))
            all_embeddings.append(best.normed_embedding.astype(np.float32))
            all_names.append(name)
            used += 1

        print(f"  {name}: {used} foto(s) enrolada(s), {skipped} omitida(s).")
        total_used += used
        total_skipped += skipped

    if not all_embeddings:
        print("[enroll] No se encontraron caras válidas. Base de datos NO actualizada.")
        sys.exit(1)

    embeddings_arr = np.stack(all_embeddings, axis=0)   # (N, 512) float32
    names_arr = np.array(all_names, dtype=object)       # (N,)

    np.savez(str(FACE_DB), embeddings=embeddings_arr, names=names_arr)
    print(f"\n[enroll] Base guardada en {FACE_DB}")
    print(f"  Total: {total_used} embedding(s) de {len(set(all_names))} persona(s), "
          f"{total_skipped} foto(s) omitida(s).")


if __name__ == "__main__":
    enroll_all()
