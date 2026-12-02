"""Store the EXBO skin classification on catalog items."""

from alembic import op
import sqlalchemy as sa

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("master_items", sa.Column("is_skin", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("master_items", "is_skin")
