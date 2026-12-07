"""Persist the HubSpot contact lookup outcome.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "contact_extractions", sa.Column("hubspot_lookup_status", sa.String(16), nullable=True)
    )
    op.add_column(
        "contact_extractions", sa.Column("hubspot_contact_id", sa.String(64), nullable=True)
    )
    op.add_column(
        "contact_extractions", sa.Column("hubspot_lookup_error", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    for column in ("hubspot_lookup_error", "hubspot_contact_id", "hubspot_lookup_status"):
        op.drop_column("contact_extractions", column)
