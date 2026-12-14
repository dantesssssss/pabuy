"""Repository protocols. Implementations live in ``infrastructure.persistence.repositories``.

Repositories work with domain entities only. Writes take effect in the caller's transaction,
which the presentation layer opens and commits once per update.
"""

from typing import Protocol

from checklist_bot.domain.entities import User


class UserRepository(Protocol):
    async def get_by_telegram_id(self, telegram_id: int) -> User | None: ...

    async def add(self, user: User) -> None: ...

    async def update(self, user: User) -> None:
        """Persist changes to an existing user's profile fields."""
        ...
