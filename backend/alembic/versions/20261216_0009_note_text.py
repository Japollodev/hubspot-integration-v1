"""Store the plain text of each timeline note, for the Step 6 PDF summary.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("contact_saves", sa.Column("note_text", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("contact_saves", "note_text")
