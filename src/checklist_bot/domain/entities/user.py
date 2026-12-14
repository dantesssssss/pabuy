"""User: a Telegram account that has started the bot."""

from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID, uuid4


@dataclass(slots=True, kw_only=True)
class User:
    id: UUID
    telegram_id: int
    first_name: str
    username: str | None
    created_at: datetime

    @classmethod
    def register(
        cls, *, telegram_id: int, first_name: str, username: str | None, now: datetime
    ) -> Self:
        """Create a user on first contact with the bot."""
        return cls(
            id=uuid4(),
            telegram_id=telegram_id,
            first_name=first_name,
            username=username,
            created_at=now,
        )

    def update_profile(self, *, first_name: str, username: str | None) -> bool:
        """Apply the profile Telegram currently reports. Returns whether anything changed.

        Users can change their first name and username at any time; the stored copy is what
        other members see (e.g. "completed by"), so it is kept current.
        """
        if (self.first_name, self.username) == (first_name, username):
            return False
        self.first_name = first_name
        self.username = username
        return True
