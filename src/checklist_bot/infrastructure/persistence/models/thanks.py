"""ORM model for ``thank_you_phrases``."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from checklist_bot.domain.enums import PhraseStatus
from checklist_bot.infrastructure.persistence.models.base import Base
from checklist_bot.infrastructure.persistence.models.types import UtcDateTime


class ThankYouPhraseModel(Base):
    __tablename__ = "thank_you_phrases"
    __table_args__ = (
        CheckConstraint(
            "(status = 'PENDING') = (decided_at IS NULL)", name="decided_unless_pending"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(String(60))
    # The folded text: a phrase is suggested once, whatever came of it.
    text_key: Mapped[str] = mapped_column(String(240), unique=True)
    status: Mapped[PhraseStatus] = mapped_column(
        Enum(
            PhraseStatus, name="phrase_status", native_enum=False, create_constraint=True, length=16
        )
    )
    # Indexed: deleting a user cascades through it, and each user's waiting ones are counted.
    suggested_by: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    decided_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
