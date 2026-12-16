"""Use cases about lists and their items.

Every method that takes a list or item ID first checks that the acting user is a member.
IDs come from callback data, which a modified Telegram client can forge.
"""

from collections.abc import Iterable
from uuid import UUID

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.repositories import (
    ChecklistRepository,
    DealRepository,
    ItemRepository,
    UserRepository,
)
from checklist_bot.application.interfaces.unit_of_work import UnitOfWork
from checklist_bot.application.read_models import ChecklistSummary, ChecklistView, ListChange
from checklist_bot.application.services.access import (
    ensure_room_for_another_list,
    other_members,
    require_membership,
)
from checklist_bot.domain.entities import (
    MAX_ACTIVE_ITEMS,
    Checklist,
    ListItem,
    ListMember,
    Offer,
    User,
)
from checklist_bot.domain.entities.deals import store_date
from checklist_bot.domain.enums import ListType
from checklist_bot.domain.exceptions import (
    InvalidItemTitleError,
    ItemNotFoundError,
    ListFullError,
    ListNotFoundError,
)


class ChecklistService:
    def __init__(
        self,
        checklists: ChecklistRepository,
        items: ItemRepository,
        users: UserRepository,
        uow: UnitOfWork,
        clock: Clock = utc_now,
        *,
        deals: DealRepository | None = None,
    ) -> None:
        """``deals`` is None when this server has no deal search."""
        self._checklists = checklists
        self._items = items
        self._users = users
        self._uow = uow
        self._clock = clock
        self._deals = deals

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
            deal_search=self._deals is not None,
            deals=await self._best_deals(checklist, items),
        )

    async def add_items(
        self, *, actor: User, list_id: UUID, titles: Iterable[str]
    ) -> tuple[ListChange, list[ListItem]]:
        """Append one item per non-blank title, keeping their order.

        Returns the change, with the other members to tell, and the new items.
        """
        # Lock before reading anything: another member may be adding to this list right now,
        # and the cap check and the positions must count their items too.
        await self._checklists.lock(list_id)
        checklist, _ = await require_membership(self._checklists, actor, list_id)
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
        others = await self._others(list_id, actor)
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=others), new_items

    async def set_item_completed(
        self, *, actor: User, item_id: UUID, completed: bool
    ) -> tuple[ListChange, ListItem]:
        """Tick or untick an item. Returns the change and the item.

        If the item already was in that state, nothing changes and there is no one to tell.
        """
        item, _ = await self._require_item(actor, item_id)
        # Read the item again under the lock: another member may have just ticked, unticked
        # or removed it, and the first tick must keep the credit.
        await self._checklists.lock(item.list_id)
        item, checklist = await self._require_item(actor, item_id)
        if item.is_completed and not completed:
            await self._ensure_room(item.list_id, adding=1)
        now = self._clock()
        others: list[User] = []
        if item.set_completed(completed, by=actor.id, at=now):
            await self._items.update(item)
            await self._checklists.touch(item.list_id, now)
            others = await self._others(item.list_id, actor)
        # Commit even if nothing changed, to release the lock.
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=others), item

    async def remove_item(self, *, actor: User, item_id: UUID) -> tuple[ListChange, ListItem]:
        """Delete an item permanently. Returns the change and the removed item."""
        item, _ = await self._require_item(actor, item_id)
        # Under the lock, so that of two members removing it at once only one reports it.
        await self._checklists.lock(item.list_id)
        item, checklist = await self._require_item(actor, item_id)
        await self._items.delete(item.id)
        await self._checklists.touch(item.list_id, self._clock())
        others = await self._others(item.list_id, actor)
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=others), item

    async def clear_completed(self, *, actor: User, list_id: UUID) -> tuple[ListChange, int]:
        """Delete all completed items of a list. Returns the change and how many went."""
        await self._checklists.lock(list_id)
        checklist, _ = await require_membership(self._checklists, actor, list_id)
        deleted = await self._items.delete_completed(list_id)
        others: list[User] = []
        if deleted:
            await self._checklists.touch(list_id, self._clock())
            others = await self._others(list_id, actor)
        # Commit even if nothing matched: on SQLite a DELETE takes the write lock regardless,
        # and it must not be held while the handler talks to Telegram.
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=others), deleted

    async def rename_list(self, *, actor: User, list_id: UUID, name: str) -> tuple[ListChange, str]:
        """Any member may rename a list. Returns the change and the list's previous name."""
        # Under the lock, so that the previous name is the one the others last saw.
        await self._checklists.lock(list_id)
        checklist, _ = await require_membership(self._checklists, actor, list_id)
        previous_name = checklist.name
        others: list[User] = []
        if checklist.rename(name, now=self._clock()):
            await self._checklists.update(checklist)
            others = await self._others(list_id, actor)
        # Commit even if the name did not change, to release the lock.
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=others), previous_name

    async def delete_list(self, *, actor: User, list_id: UUID) -> ListChange:
        """Delete a list with all its items. Owner only.

        Returns the deleted list and the other members, who should be told.
        """
        # Lock first, so that someone joining right now is either told or not let in.
        await self._checklists.lock(list_id)
        checklist, member = await require_membership(self._checklists, actor, list_id)
        member.ensure_can_delete_list()
        others = await self._others(list_id, actor)
        await self._checklists.delete(list_id)
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=others)

    async def _best_deals(self, checklist: Checklist, items: list[ListItem]) -> dict[UUID, Offer]:
        """The cheapest offer running today for each open item that has one."""
        if self._deals is None or not checklist.deal_stores:
            return {}
        today = store_date(self._clock())
        matched = await self._deals.matched_offers(checklist.id, today=today)
        best: dict[UUID, Offer] = {}
        for item in items:
            running = [o for o in matched.get(item.id, []) if o.runs_on(today)]
            if running and not item.is_completed:
                best[item.id] = running[0]
        return best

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

    async def _require_item(self, actor: User, item_id: UUID) -> tuple[ListItem, Checklist]:
        item = await self._items.get(item_id)
        if item is None:
            raise ItemNotFoundError
        try:
            checklist, _ = await require_membership(self._checklists, actor, item.list_id)
        except ListNotFoundError:
            # Same answer for "missing" and "not yours", so IDs reveal nothing.
            raise ItemNotFoundError from None
        return item, checklist

    async def _others(self, list_id: UUID, actor: User) -> list[User]:
        return await other_members(self._checklists, self._users, list_id, actor)
