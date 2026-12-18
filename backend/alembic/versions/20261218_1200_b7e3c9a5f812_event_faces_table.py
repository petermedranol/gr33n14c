"""event_faces_table: add cctv_event_faces for multi-face per detection event

Revision: b7e3c9a5f812
Down revision: fa3b8c1d2e45
Date: 2026-12-18 12:00:00.000000

Creates cctv_event_faces, which stores one row per detected face per event
(face_idx ordered by bounding-box area desc).  Existing data is not changed.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# Revision identifiers used by Alembic to track history
revision: str = 'b7e3c9a5f812'
down_revision: Union[str, None] = 'fa3b8c1d2e45'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create the cctv_event_faces table and its index."""
    op.create_table(
        'cctv_event_faces',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('event_id', sa.Integer(), nullable=False),
        sa.Column('face_idx', sa.Integer(), nullable=False),
        sa.Column('embedding', sa.LargeBinary(), nullable=False),
        sa.Column('bbox', sa.String(length=64), nullable=False),
        sa.Column('person_name', sa.String(length=64), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_cctv_event_faces_id'),
        'cctv_event_faces',
        ['id'],
        unique=False,
    )
    op.create_index(
        'ix_cctv_event_faces_event_id',
        'cctv_event_faces',
        ['event_id'],
        unique=False,
    )


def downgrade() -> None:
    """Drop the cctv_event_faces table."""
    op.drop_index('ix_cctv_event_faces_event_id', table_name='cctv_event_faces')
    op.drop_index(op.f('ix_cctv_event_faces_id'), table_name='cctv_event_faces')
    op.drop_table('cctv_event_faces')
