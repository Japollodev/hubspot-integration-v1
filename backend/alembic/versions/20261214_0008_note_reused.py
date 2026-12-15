"""Step 5c (5c review #3): record when a save reused an earlier upload's note.

A repeat upload of the same photo points at the first upload's note instead of adding a
second one. `note_reused` lets the page say "already on the timeline" instead of "note added".
Its own migration because 0007 may already be applied on dev databases.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "contact_saves",
        sa.Column("note_reused", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("contact_saves", "note_reused")
