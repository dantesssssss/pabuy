"""Use cases about lists and their items.

Every method that takes a list or item ID first checks that the acting user is a member.
IDs come from callback data, which a modified Telegram client can forge.
"""

from collections.abc import Iterable
from uuid import UUID

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.repositories import (
    ChecklistRepository,
    ItemRepository,
    UserRepository,
)
from checklist_bot.application.interfaces.unit_of_work import UnitOfWork
from checklist_bot.application.read_models import ChecklistSummary, ChecklistView, ListChange
from checklist_bot.application.services.access import (
    ensure_room_for_another_list,
    require_membership,
)
from checklist_bot.domain.entities import MAX_ACTIVE_ITEMS, Checklist, ListItem, ListMember, User
from checklist_bot.domain.enums import ListType
from checklist_bot.domain.exceptions import (
    InvalidItemTitleError,
    ItemNotFoundError,
    ListFullError,
)


class ChecklistService:
    def __init__(
        self,
        checklists: ChecklistRepository,
        items: ItemRepository,
        users: UserRepository,
        uow: UnitOfWork,
        clock: Clock = utc_now,
    ) -> None:
        self._checklists = checklists
        self._items = items
        self._users = users
        self._uow = uow
        self._clock = clock

    async def create_list(self, *, actor: User, name: str, list_type: ListType) -> Checklist:
        """Create a list owned by ``actor``."""
        now = self._clock()
        checklist = Checklist.create(name=name, list_type=list_type, owner_id=actor.id, now=now)
        await ensure_room_for_another_list(self._checklists, actor)
        owner = ListMember.owner(list_id=checklist.id, user_id=actor.id, now=now)
        await self._checklists.add(checklist, owner)
        await self._uow.commit()
        return checklist

    async def lists_for(self, actor: User) -> list[ChecklistSummary]:
        return await self._checklists.summaries_for_user(actor.id)

    async def view(self, *, actor: User, list_id: UUID) -> ChecklistView:
        checklist, member = await require_membership(self._checklists, actor, list_id)
        items = await self._items.for_list(list_id)
        members = await self._checklists.members(list_id)
        users = await self._users.get_many([m.user_id for m in members])
        return ChecklistView(
            checklist=checklist,
            role=member.role,
            items=items,
            members={user.id: user for user in users},
        )

    async def add_items(
        self, *, actor: User, list_id: UUID, titles: Iterable[str]
    ) -> list[ListItem]:
        """Append one item per non-blank title, keeping their order."""
        # Lock before reading anything: another member may be adding to this list right now,
        # and the cap check and the positions must count their items too.
        await self._checklists.lock(list_id)
        await require_membership(self._checklists, actor, list_id)
        wanted = [title for title in titles if title.strip()]
        if not wanted:
            raise InvalidItemTitleError("Send at least one item.")

        await self._ensure_room(list_id, adding=len(wanted))

        now = self._clock()
        last_position = await self._items.max_position(list_id)
        new_items = [
            ListItem.create(list_id=list_id, title=title, position=last_position + offset, now=now)
            for offset, title in enumerate(wanted, start=1)
        ]
        await self._items.add_many(new_items)
        await self._checklists.touch(list_id, now)
        await self._uow.commit()
        return new_items

    async def set_item_completed(self, *, actor: User, item_id: UUID, completed: bool) -> UUID:
        """Tick or untick an item. Returns the item's list ID."""
        list_id = (await self._require_item(actor, item_id)).list_id
        # Read the item again under the lock: another member may have just ticked, unticked
        # or removed it, and the first tick must keep the credit.
        await self._checklists.lock(list_id)
        item = await self._require_item(actor, item_id)
        if item.is_completed and not completed:
            await self._ensure_room(list_id, adding=1)
        now = self._clock()
        if item.set_completed(completed, by=actor.id, at=now):
            await self._items.update(item)
            await self._checklists.touch(list_id, now)
        # Commit even if nothing changed, to release the lock.
        await self._uow.commit()
        return list_id

    async def remove_item(self, *, actor: User, item_id: UUID) -> UUID:
        """Delete an item permanently. Returns the item's list ID."""
        item = await self._require_item(actor, item_id)
        await self._items.delete(item.id)
        await self._checklists.touch(item.list_id, self._clock())
        await self._uow.commit()
        return item.list_id

    async def clear_completed(self, *, actor: User, list_id: UUID) -> int:
        """Delete all completed items of a list. Returns how many were deleted."""
        await require_membership(self._checklists, actor, list_id)
        deleted = await self._items.delete_completed(list_id)
        if deleted:
            await self._checklists.touch(list_id, self._clock())
        # Commit even if nothing matched: on SQLite a DELETE takes the write lock regardless,
        # and it must not be held while the handler talks to Telegram.
        await self._uow.commit()
        return deleted

    async def rename_list(self, *, actor: User, list_id: UUID, name: str) -> Checklist:
        """Any member may rename a list."""
        checklist, _ = await require_membership(self._checklists, actor, list_id)
        if checklist.rename(name, now=self._clock()):
            await self._checklists.update(checklist)
            await self._uow.commit()
        return checklist

    async def delete_list(self, *, actor: User, list_id: UUID) -> ListChange:
        """Delete a list with all its items. Owner only.

        Returns the deleted list and the other members, who should be told.
        """
        # Lock first, so that someone joining right now is either told or not let in.
        await self._checklists.lock(list_id)
        checklist, member = await require_membership(self._checklists, actor, list_id)
        member.ensure_can_delete_list()
        members = await self._checklists.members(list_id)
        others = [m.user_id for m in members if m.user_id != actor.id]
        await self._checklists.delete(list_id)
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=await self._users.get_many(others))

    async def _ensure_room(self, list_id: UUID, *, adding: int) -> None:
        """Raise ``ListFullError`` if ``adding`` more open items would exceed the cap."""
        free = MAX_ACTIVE_ITEMS - await self._items.count_active(list_id)
        if adding <= free:
            return
        if free <= 0:
            msg = (
                f"This list already has {MAX_ACTIVE_ITEMS} open items, the most it can hold. "
                "Tick off or remove some first."
            )
        else:
            msg = f"Only {free} more open item{'' if free == 1 else 's'} fit in this list."
        raise ListFullError(msg)

    async def _require_item(self, actor: User, item_id: UUID) -> ListItem:
        item = await self._items.get(item_id)
        if item is None or await self._checklists.get_member(item.list_id, actor.id) is None:
            # Same answer for "missing" and "not yours", so IDs reveal nothing.
            raise ItemNotFoundError
        return item
