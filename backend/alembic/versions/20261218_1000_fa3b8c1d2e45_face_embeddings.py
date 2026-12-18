"""face embeddings: add embedding/person_name to detection events, create known_faces table

Revision: fa3b8c1d2e45
Down revision: c7d1e9f4a2b3
Date: 2026-12-18 10:00:00.000000

Adds two nullable columns to cctv_detection_events (embedding LargeBinary,
person_name String(64)) and creates the cctv_known_faces table that holds
labelled face embeddings for identity suggestion (Pi-side cosine match).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# Revision identifiers used by Alembic to track history
revision: str = 'fa3b8c1d2e45'
down_revision: Union[str, None] = 'c7d1e9f4a2b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Apply the schema changes."""
    # ── cctv_detection_events: add embedding + person_name columns ──────────────
    op.add_column(
        'cctv_detection_events',
        sa.Column('embedding', sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        'cctv_detection_events',
        sa.Column('person_name', sa.String(length=64), nullable=True),
    )
    op.create_index(
        op.f('ix_cctv_detection_events_person_name'),
        'cctv_detection_events',
        ['person_name'],
        unique=False,
    )

    # ── cctv_known_faces: new table for labelled face embeddings ────────────────
    op.create_table(
        'cctv_known_faces',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('embedding', sa.LargeBinary(), nullable=False),
        sa.Column('source_event_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_cctv_known_faces_id'), 'cctv_known_faces', ['id'], unique=False)
    op.create_index(op.f('ix_cctv_known_faces_name'), 'cctv_known_faces', ['name'], unique=False)


def downgrade() -> None:
    """Revert the schema changes."""
    op.drop_index(op.f('ix_cctv_known_faces_name'), table_name='cctv_known_faces')
    op.drop_index(op.f('ix_cctv_known_faces_id'), table_name='cctv_known_faces')
    op.drop_table('cctv_known_faces')

    op.drop_index(op.f('ix_cctv_detection_events_person_name'), table_name='cctv_detection_events')
    op.drop_column('cctv_detection_events', 'person_name')
    op.drop_column('cctv_detection_events', 'embedding')
