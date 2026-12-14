"""Repository protocols. Implementations live in ``infrastructure.persistence.repositories``.

Repositories work with domain entities and read models only. They write within the
caller's transaction and never commit; services commit through ``UnitOfWork``.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from checklist_bot.application.read_models import ChecklistSummary
from checklist_bot.domain.entities import Checklist, ListItem, ListMember, User


class UserRepository(Protocol):
    async def get_by_telegram_id(self, telegram_id: int) -> User | None: ...

    async def get_many(self, user_ids: Sequence[UUID]) -> list[User]: ...

    async def add(self, user: User) -> None: ...

    async def update(self, user: User) -> None:
        """Persist changes to an existing user's profile fields."""
        ...


class ChecklistRepository(Protocol):
    """Lists and their memberships."""

    async def add(self, checklist: Checklist, owner: ListMember) -> None: ...

    async def get(self, list_id: UUID) -> Checklist | None: ...

    async def get_member(self, list_id: UUID, user_id: UUID) -> ListMember | None: ...

    async def members(self, list_id: UUID) -> list[ListMember]: ...

    async def summaries_for_user(self, user_id: UUID) -> list[ChecklistSummary]:
        """Lists the user belongs to, most recently changed first."""
        ...

    async def touch(self, list_id: UUID, now: datetime) -> None:
        """Record that the list or one of its items changed."""
        ...

    async def delete(self, list_id: UUID) -> None:
        """Delete the list together with its members and items."""
        ...


class ItemRepository(Protocol):
    async def add_many(self, items: Sequence[ListItem]) -> None: ...

    async def get(self, item_id: UUID) -> ListItem | None: ...

    async def for_list(self, list_id: UUID) -> list[ListItem]:
        """All items of a list, ordered by position."""
        ...

    async def count_active(self, list_id: UUID) -> int: ...

    async def max_position(self, list_id: UUID) -> int:
        """The highest position in the list, or 0 if it has no items."""
        ...

    async def update(self, item: ListItem) -> None:
        """Persist changes to an item's completion state."""
        ...

    async def delete(self, item_id: UUID) -> None: ...

    async def delete_completed(self, list_id: UUID) -> int:
        """Delete the list's completed items and return how many were deleted."""
        ...
