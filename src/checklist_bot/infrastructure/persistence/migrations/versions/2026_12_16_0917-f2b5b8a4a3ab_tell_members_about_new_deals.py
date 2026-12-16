"""tell members about new deals

Revision ID: f2b5b8a4a3ab
Revises: 79077e1ef5c3
Create Date: 2026-12-16 09:17:04.688054

"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f2b5b8a4a3ab"
down_revision: str | Sequence[str] | None = "79077e1ef5c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("list_deal_stores", schema=None) as batch_op:
        batch_op.add_column(sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True))
    # Stores already watched count as told about every offer saved so far: the first
    # new-deal messages are about leaflets that come after this revision.
    op.execute(
        sa.text("UPDATE list_deal_stores SET notified_at = :now").bindparams(
            sa.bindparam("now", value=datetime.now(UTC), type_=sa.DateTime(timezone=True))
        )
    )

    # Offers saved before this revision: when their leaflet's first pages were read.
    with op.batch_alter_table("offers", schema=None) as batch_op:
        batch_op.add_column(sa.Column("imported_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE offers SET imported_at = "
        "(SELECT imported_at FROM leaflets WHERE leaflets.id = offers.leaflet_id)"
    )
    with op.batch_alter_table("offers", schema=None) as batch_op:
        batch_op.alter_column(
            "imported_at", existing_type=sa.DateTime(timezone=True), nullable=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("offers", schema=None) as batch_op:
        batch_op.drop_column("imported_at")

    with op.batch_alter_table("list_deal_stores", schema=None) as batch_op:
        batch_op.drop_column("notified_at")
