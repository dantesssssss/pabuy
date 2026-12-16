"""add deal search to lists

Revision ID: 79077e1ef5c3
Revises: f1847bfd1f2c
Create Date: 2026-12-15 21:59:05.557459

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "79077e1ef5c3"
down_revision: str | Sequence[str] | None = "f1847bfd1f2c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "list_deal_stores",
        sa.Column("list_id", sa.Uuid(), nullable=False),
        sa.Column(
            "store",
            sa.Enum(
                "LIDL",
                "BIEDRONKA",
                "AUCHAN",
                "ROSSMANN",
                "HEBE",
                name="store",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["list_id"],
            ["lists.id"],
            name=op.f("fk_list_deal_stores_list_id_lists"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("list_id", "store", name=op.f("pk_list_deal_stores")),
    )
    op.create_table(
        "item_deals",
        sa.Column("item_id", sa.Uuid(), nullable=False),
        sa.Column("offer_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["item_id"],
            ["list_items.id"],
            name=op.f("fk_item_deals_item_id_list_items"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["offer_id"],
            ["offers.id"],
            name=op.f("fk_item_deals_offer_id_offers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("item_id", "offer_id", name=op.f("pk_item_deals")),
    )
    with op.batch_alter_table("item_deals", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_item_deals_offer_id"), ["offer_id"], unique=False)

    # Leaflets imported before this revision got their offers when they were first read.
    with op.batch_alter_table("leaflets", schema=None) as batch_op:
        batch_op.add_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE leaflets SET updated_at = imported_at")
    with op.batch_alter_table("leaflets", schema=None) as batch_op:
        batch_op.alter_column(
            "updated_at", existing_type=sa.DateTime(timezone=True), nullable=False
        )

    with op.batch_alter_table("lists", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("deals_matched_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("lists", schema=None) as batch_op:
        batch_op.drop_column("deals_matched_at")

    with op.batch_alter_table("leaflets", schema=None) as batch_op:
        batch_op.drop_column("updated_at")

    with op.batch_alter_table("item_deals", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_item_deals_offer_id"))

    op.drop_table("item_deals")
    op.drop_table("list_deal_stores")
