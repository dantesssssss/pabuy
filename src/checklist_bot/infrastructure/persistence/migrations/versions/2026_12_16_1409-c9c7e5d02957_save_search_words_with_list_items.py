"""save search words with list items

Revision ID: c9c7e5d02957
Revises: f2b5b8a4a3ab
Create Date: 2026-12-16 14:09:44.981265

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c9c7e5d02957"
down_revision: str | Sequence[str] | None = "f2b5b8a4a3ab"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "item_search_words",
        sa.Column("item_id", sa.Uuid(), nullable=False),
        sa.Column("words", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["list_items.id"],
            name=op.f("fk_item_search_words_item_id_list_items"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("item_id", name=op.f("pk_item_search_words")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("item_search_words")
