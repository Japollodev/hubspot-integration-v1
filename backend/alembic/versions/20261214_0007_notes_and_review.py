"""Step 5c: upload kind + transcribed notes, and the user's corrections from the review page.

0005 already shipped, so these columns get their own migration instead of being folded in.
`contact_saves.status` is a plain VARCHAR(16), so the new `skipped` value needs no change.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("contact_extractions", sa.Column("source_kind", sa.String(32), nullable=True))
    op.add_column("contact_extractions", sa.Column("notes", sa.Text(), nullable=True))
    op.add_column("contact_saves", sa.Column("corrections", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("contact_saves", "corrections")
    op.drop_column("contact_extractions", "notes")
    op.drop_column("contact_extractions", "source_kind")
