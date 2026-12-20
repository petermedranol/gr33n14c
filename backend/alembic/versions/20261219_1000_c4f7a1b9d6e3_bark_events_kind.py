"""bark_events_kind: add kind column to cctv_bark_events

Revision: c4f7a1b9d6e3
Down revision: b7e3c9a5f812
Date: 2026-12-19 10:00:00.000000

Adds a 'kind' column to cctv_bark_events so the same table can store both dog
barks ("bark") and broken-glass events ("glass") from the PANNs detector.
Existing rows default to "bark".
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# Revision identifiers used by Alembic to track history
revision: str = 'c4f7a1b9d6e3'
down_revision: Union[str, None] = 'b7e3c9a5f812'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the kind column (default 'bark')."""
    op.add_column(
        'cctv_bark_events',
        sa.Column('kind', sa.String(16), nullable=False, server_default='bark'),
    )


def downgrade() -> None:
    """Drop the kind column."""
    op.drop_column('cctv_bark_events', 'kind')
