"""User: a Telegram account that has started the bot."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Self
from uuid import UUID, uuid4

# How stale the stored "last seen" may get: it is saved at most this often per user, so a
# busy user does not cost a database write on every tap.
SEEN_EVERY = timedelta(hours=1)


@dataclass(slots=True, kw_only=True)
class User:
    id: UUID
    telegram_id: int
    first_name: str
    username: str | None
    created_at: datetime
    # When the user last used the bot, at most SEEN_EVERY ago while they use it; None for
    # users not seen since this was first recorded.
    last_seen_at: datetime | None = None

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
            last_seen_at=now,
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

    def seen(self, now: datetime) -> bool:
        """Note that the user used the bot at ``now``. Returns whether ``last_seen_at``
        moved: only when it was unset or over ``SEEN_EVERY`` old."""
        if self.last_seen_at is not None and now - self.last_seen_at < SEEN_EVERY:
            return False
        self.last_seen_at = now
        return True
