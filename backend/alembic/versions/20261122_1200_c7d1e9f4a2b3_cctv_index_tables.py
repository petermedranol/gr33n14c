"""cctv index tables

Revision: c7d1e9f4a2b3
Down revision: bd2ff2092cd4
Date: 2026-11-22 12:00:00.000000

Creates the PostgreSQL index tables for CCTV recordings, person-detection events
and bark events, replacing the per-request disk scans + JSONL logs. Purely
additive: three new tables, no changes to existing tables.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# Revision identifiers used by Alembic to track history
revision: str = 'c7d1e9f4a2b3'
down_revision: Union[str, None] = 'bd2ff2092cd4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Apply the schema changes."""
    # Recordings index (kept in sync with the USB disk by the reconciler).
    op.create_table(
        'cctv_recordings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('camera', sa.String(length=32), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('start', sa.DateTime(timezone=False), nullable=False),
        sa.Column('size', sa.BigInteger(), server_default=sa.text('0'), nullable=False),
        sa.Column('web_ready', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('backed_up', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('camera', 'name', name='uq_cctv_recordings_camera_name'),
    )
    op.create_index(op.f('ix_cctv_recordings_id'), 'cctv_recordings', ['id'], unique=False)
    op.create_index(op.f('ix_cctv_recordings_camera'), 'cctv_recordings', ['camera'], unique=False)
    op.create_index(op.f('ix_cctv_recordings_start'), 'cctv_recordings', ['start'], unique=False)
    op.create_index('ix_cctv_recordings_camera_start', 'cctv_recordings', ['camera', 'start'], unique=False)

    # Person-detection events (inserted by the token-authed ingest endpoint).
    op.create_table(
        'cctv_detection_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('camera', sa.String(length=32), nullable=False),
        sa.Column('ts', sa.String(length=32), nullable=False),
        sa.Column('start', sa.DateTime(timezone=False), nullable=False),
        sa.Column('count', sa.Integer(), server_default=sa.text('1'), nullable=False),
        sa.Column('file', sa.String(length=128), nullable=False),
        sa.Column('has_thumb', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_cctv_detection_events_id'), 'cctv_detection_events', ['id'], unique=False)
    op.create_index(op.f('ix_cctv_detection_events_camera'), 'cctv_detection_events', ['camera'], unique=False)
    op.create_index(op.f('ix_cctv_detection_events_start'), 'cctv_detection_events', ['start'], unique=False)
    op.create_index('ix_cctv_detection_events_camera_start', 'cctv_detection_events', ['camera', 'start'], unique=False)

    # Bark (ladrido) events (inserted by the token-authed ingest endpoint).
    op.create_table(
        'cctv_bark_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('camera', sa.String(length=32), nullable=False),
        sa.Column('ts', sa.String(length=32), nullable=False),
        sa.Column('start', sa.DateTime(timezone=False), nullable=False),
        sa.Column('score', sa.Float(), nullable=False),
        sa.Column('person', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('file', sa.String(length=128), nullable=False),
        sa.Column('img', sa.String(length=128), server_default=sa.text("''"), nullable=False),
        sa.Column('has_thumb', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_cctv_bark_events_id'), 'cctv_bark_events', ['id'], unique=False)
    op.create_index(op.f('ix_cctv_bark_events_camera'), 'cctv_bark_events', ['camera'], unique=False)
    op.create_index(op.f('ix_cctv_bark_events_start'), 'cctv_bark_events', ['start'], unique=False)
    op.create_index('ix_cctv_bark_events_camera_start', 'cctv_bark_events', ['camera', 'start'], unique=False)


def downgrade() -> None:
    """Revert the schema changes (drop the three tables)."""
    op.drop_index('ix_cctv_bark_events_camera_start', table_name='cctv_bark_events')
    op.drop_index(op.f('ix_cctv_bark_events_start'), table_name='cctv_bark_events')
    op.drop_index(op.f('ix_cctv_bark_events_camera'), table_name='cctv_bark_events')
    op.drop_index(op.f('ix_cctv_bark_events_id'), table_name='cctv_bark_events')
    op.drop_table('cctv_bark_events')

    op.drop_index('ix_cctv_detection_events_camera_start', table_name='cctv_detection_events')
    op.drop_index(op.f('ix_cctv_detection_events_start'), table_name='cctv_detection_events')
    op.drop_index(op.f('ix_cctv_detection_events_camera'), table_name='cctv_detection_events')
    op.drop_index(op.f('ix_cctv_detection_events_id'), table_name='cctv_detection_events')
    op.drop_table('cctv_detection_events')

    op.drop_index('ix_cctv_recordings_camera_start', table_name='cctv_recordings')
    op.drop_index(op.f('ix_cctv_recordings_start'), table_name='cctv_recordings')
    op.drop_index(op.f('ix_cctv_recordings_camera'), table_name='cctv_recordings')
    op.drop_index(op.f('ix_cctv_recordings_id'), table_name='cctv_recordings')
    op.drop_table('cctv_recordings')
