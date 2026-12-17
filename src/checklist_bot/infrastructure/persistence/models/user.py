"""ORM model for the ``users`` table."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from checklist_bot.infrastructure.persistence.models.base import Base
from checklist_bot.infrastructure.persistence.models.types import UtcDateTime


class UserModel(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    # Telegram user IDs can exceed 32 bits.
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    first_name: Mapped[str] = mapped_column(String(64))
    username: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    # Saved at most hourly per user (User.seen); NULL until first seen after it was added.
    last_seen_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
