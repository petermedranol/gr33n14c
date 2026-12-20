"""ORM models that index the CCTV footage, detection events and bark events.

The recordings/events/barks used to be discovered by scanning the USB disk
(``os.listdir`` + ``os.path.getsize`` per file) and reading JSONL logs on every
request — slow and hard on the disk once there are many files. These tables keep a
fast index instead:

- ``Recording``: one row per recorded MP4 segment. Kept in sync with the disk by a
  periodic reconciler (``app.routers.cctv.reconcile_recordings``) since the recorder
  writes segments directly to disk without notifying the backend.
- ``DetectionEvent`` / ``BarkEvent``: one row per ingested event, inserted by the
  token-authed ingest endpoints (the image/audio files still live on disk).
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class EventFace(Base):
    """One detected face within a detection event (multi-face support, Phase 2).

    Each row stores the embedding, bounding box, and optional label for a single
    face found in the event image.  Faces are ordered by bounding-box area
    (largest first) so face_idx=0 is always the most prominent face.
    """

    __tablename__ = "cctv_event_faces"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    # Foreign key (soft — no FK constraint to keep migrations simple).
    event_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    # 0 = largest face in the image, 1 = second largest, …
    face_idx: Mapped[int] = mapped_column(Integer, nullable=False)
    # Raw 512 float32 embedding (2048 bytes).  L2-normalised from InsightFace.
    embedding: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # Bounding box as comma-separated ints: "x1,y1,x2,y2"
    bbox: Mapped[str] = mapped_column(String(64), nullable=False)
    # Human-readable label set via the /faces/{idx}/label endpoint.
    person_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_cctv_event_faces_event_id", "event_id"),
    )


class Recording(Base):
    """Index of one recorded MP4 segment on the USB disk."""

    __tablename__ = "cctv_recordings"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    # Camera id (garage, patiopapas, 321) — matches the CAMERAS registry keys.
    camera: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    # Segment filename, e.g. garage_2026-11-17_15-30-00.mp4
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # Segment start, parsed from the filename. Stored WITHOUT timezone so it
    # round-trips as a naive datetime and isoformat() has no tz suffix — exactly
    # the string the frontend already consumes (``new Date(start)``).
    start: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True, nullable=False)
    # Size in bytes. BigInteger: 4K H.265 10-min segments can exceed 2 GB.
    size: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    # True once the PC has written a browser-playable H.264 copy (web/<name>).
    web_ready: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # True once the segment is uploaded to R2 (present in .r2_index.txt).
    backed_up: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("camera", "name", name="uq_cctv_recordings_camera_name"),
        Index("ix_cctv_recordings_camera_start", "camera", "start"),
    )


class DetectionEvent(Base):
    """Index of one person-detection event (image pushed by the PC detector)."""

    __tablename__ = "cctv_detection_events"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    camera: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    # Raw "YYYY-MM-DD_HH-MM-SS" timestamp — kept as-is so the image filename
    # (<cam>_<ts>.jpg) and the frontend ``ts`` field need no reformatting.
    ts: Mapped[str] = mapped_column(String(32), nullable=False)
    # Parsed start, used for ordering and the web_ready lookup. Naive (no tz).
    start: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True, nullable=False)
    count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # Stored full-image filename (served as-is, already capped at 720p).
    file: Mapped[str] = mapped_column(String(128), nullable=False)
    # Whether a thumbnail file exists alongside it (events/thumbs/<file>).
    has_thumb: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Face embedding (512 float32 = 2048 bytes), base64-decoded on ingest.
    # Null until the PC pushes an embedding for this event.
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Human-readable label set via the /label endpoint (e.g. "Pedro").
    person_name: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_cctv_detection_events_camera_start", "camera", "start"),
    )


class KnownFace(Base):
    """A labelled face embedding used for identity suggestion.

    Each row is one person's face vector, derived from a tagged detection event.
    The Pi side uses these to suggest who appears in new events (cosine similarity,
    no GPU required — pure numpy). The PC side fetches them to run real-time
    classification inside the detect loop.
    """

    __tablename__ = "cctv_known_faces"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    # Person name (display label), e.g. "Pedro".
    name: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    # Raw 512 float32 embedding (2048 bytes). L2-normalised so cosine = dot product.
    embedding: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    # Detection event this embedding came from (optional backlink for upsert by source).
    source_event_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BarkEvent(Base):
    """Index of one bark (ladrido) event (audio + optional snapshot)."""

    __tablename__ = "cctv_bark_events"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    camera: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    ts: Mapped[str] = mapped_column(String(32), nullable=False)
    start: Mapped[datetime] = mapped_column(DateTime(timezone=False), index=True, nullable=False)
    # Event type: "bark" (dog) or "glass" (broken glass). Both share this table
    # since they come from the same PANNs detector.
    kind: Mapped[str] = mapped_column(String(16), default="bark", server_default="bark", nullable=False)
    # Bark confidence 0..1 from the PANNs model.
    score: Mapped[float] = mapped_column(Float, nullable=False)
    # 1 if a person was present (audio+video fusion), 0 for ambient.
    person: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # WAV clip filename.
    file: Mapped[str] = mapped_column(String(128), nullable=False)
    # Snapshot filename ('' if none).
    img: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    has_thumb: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_cctv_bark_events_camera_start", "camera", "start"),
    )
