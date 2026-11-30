"""Record when catalog items first appeared for the auction audit.

Revision ID: 0050
Revises: 0048
Create Date: 2026-11-30
"""
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa

revision = "0050"
down_revision = "0048"
branch_labels = None
depends_on = None

# The documented catalog import from 2026-11-30 (docs/CHANGELOG.md).
IMPORT_DATE = datetime(2026, 11, 30, tzinfo=timezone.utc)
IMPORTED_ITEM_IDS = (
    "0rmgd", "1r3k1", "1r4j1", "1rdrg", "4koro", "4q31n", "5ld90", "5ldl1",
    "6w61n", "6wrwp", "7lrl6", "96m6l", "96pnz", "g4046", "g4pvp", "g4v2p",
    "kn9mp", "m09oj", "ojmm", "p6l4d", "rwy5g", "zz7zy",
)


def upgrade() -> None:
    # Adding the default separately keeps unknown dates NULL on legacy rows.
    op.add_column(
        "master_items",
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.alter_column("master_items", "first_seen_at", server_default=sa.func.now())
    master_items = sa.table(
        "master_items",
        sa.column("item_id", sa.String()),
        sa.column("first_seen_at", sa.DateTime(timezone=True)),
    )
    op.execute(
        master_items.update()
        .where(master_items.c.item_id.in_(IMPORTED_ITEM_IDS))
        .values(first_seen_at=IMPORT_DATE)
    )


def downgrade() -> None:
    op.drop_column("master_items", "first_seen_at")
