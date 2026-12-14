"""ORM model for ``invitations``."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from checklist_bot.infrastructure.persistence.models.base import Base
from checklist_bot.infrastructure.persistence.models.types import UtcDateTime


class InvitationModel(Base):
    __tablename__ = "invitations"
    __table_args__ = (
        # accepted_by may become NULL later (ON DELETE SET NULL), accepted_at never does.
        CheckConstraint(
            "accepted_by IS NULL OR accepted_at IS NOT NULL", name="acceptance_consistent"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    # Indexed: deleting a list cascades through it.
    list_id: Mapped[UUID] = mapped_column(ForeignKey("lists.id", ondelete="CASCADE"), index=True)
    # SHA-256 of the token, hex-encoded. The token itself is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
    accepted_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    accepted_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
