from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.domain.entities import MAX_ACTIVE_ITEMS, MAX_LISTS_PER_USER, ListMember, User
from checklist_bot.domain.enums import ListType, MemberRole
from checklist_bot.domain.exceptions import (
    InvalidItemTitleError,
    ItemNotFoundError,
    ListFullError,
    ListNotFoundError,
    PermissionDeniedError,
    TooManyListsError,
)
from fakes import (
    FakeChecklistRepository,
    FakeItemRepository,
    FakeUnitOfWork,
    FakeUserRepository,
)

START = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


class Harness:
    def __init__(self) -> None:
        self.now = START
        self.users = FakeUserRepository()
        self.items = FakeItemRepository()
        self.checklists = FakeChecklistRepository(self.items)
        self.uow = FakeUnitOfWork()
        self.service = ChecklistService(
            self.checklists, self.items, self.users, self.uow, clock=lambda: self.now
        )

    def user(self, telegram_id: int, name: str) -> User:
        user = User.register(telegram_id=telegram_id, first_name=name, username=None, now=START)
        self.users.users[telegram_id] = user
        return user

    async def new_list(self, owner: User, *titles: str) -> UUID:
        checklist = await self.service.create_list(
            actor=owner, name="Groceries", list_type=ListType.SHOPPING
        )
        if titles:
            await self.service.add_items(actor=owner, list_id=checklist.id, titles=titles)
        return checklist.id

    def tick(self, seconds: int = 1) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def h() -> Harness:
    return Harness()


async def test_creator_becomes_the_owner(h: Harness) -> None:
    anna = h.user(1, "Anna")

    list_id = await h.new_list(anna)

    member = await h.checklists.get_member(list_id, anna.id)
    assert member is not None
    assert member.role is MemberRole.OWNER
    assert h.uow.commits == 1


async def test_overview_shows_only_own_lists_with_counts(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna, "Milk", "Bread")
    await h.new_list(boris, "Nails")
    [milk, _] = await h.items.for_list(list_id)
    await h.service.set_item_completed(actor=anna, item_id=milk.id, completed=True)

    [summary] = await h.service.lists_for(anna)

    assert (summary.id, summary.total_items, summary.done_items) == (list_id, 2, 1)


async def test_non_members_cannot_see_a_list(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)

    with pytest.raises(ListNotFoundError):
        await h.service.view(actor=boris, list_id=list_id)


async def test_items_are_appended_in_order_skipping_blank_lines(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Milk")
    commits_before = h.uow.commits

    await h.service.add_items(actor=anna, list_id=list_id, titles=["Bread", "  ", "", "Eggs"])

    view = await h.service.view(actor=anna, list_id=list_id)
    assert [(item.title, item.position) for item in view.items] == [
        ("Milk", 1),
        ("Bread", 2),
        ("Eggs", 3),
    ]
    assert h.uow.commits == commits_before + 1


async def test_adding_only_blank_lines_is_rejected(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna)

    with pytest.raises(InvalidItemTitleError):
        await h.service.add_items(actor=anna, list_id=list_id, titles=["", "  "])


async def test_open_items_are_capped(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, *[f"item {n}" for n in range(MAX_ACTIVE_ITEMS)])

    with pytest.raises(ListFullError):
        await h.service.add_items(actor=anna, list_id=list_id, titles=["one too many"])
    assert len(await h.items.for_list(list_id)) == MAX_ACTIVE_ITEMS


async def test_completed_items_do_not_count_towards_the_cap(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, *[f"item {n}" for n in range(MAX_ACTIVE_ITEMS)])
    first = (await h.items.for_list(list_id))[0]
    await h.service.set_item_completed(actor=anna, item_id=first.id, completed=True)

    await h.service.add_items(actor=anna, list_id=list_id, titles=["fits now"])


async def test_unticking_cannot_push_a_list_past_the_cap(h: Harness) -> None:
    """Regression: only adding checked the cap, so tick, add, untick grew lists past it."""
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, *[f"item {n}" for n in range(MAX_ACTIVE_ITEMS)])
    first = (await h.items.for_list(list_id))[0]
    await h.service.set_item_completed(actor=anna, item_id=first.id, completed=True)
    await h.service.add_items(actor=anna, list_id=list_id, titles=["takes the free place"])

    with pytest.raises(ListFullError, match="Tick off or remove some first"):
        await h.service.set_item_completed(actor=anna, item_id=first.id, completed=False)
    assert (await h.items.get(first.id) or first).is_completed is True


async def test_a_batch_that_does_not_fit_says_how_many_do(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Milk")

    with pytest.raises(ListFullError, match=f"Only {MAX_ACTIVE_ITEMS - 1} more open items fit"):
        await h.service.add_items(
            actor=anna, list_id=list_id, titles=[f"item {n}" for n in range(MAX_ACTIVE_ITEMS)]
        )
    assert len(await h.items.for_list(list_id)) == 1


async def test_number_of_lists_per_user_is_capped(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    for _ in range(MAX_LISTS_PER_USER):
        await h.new_list(anna)

    with pytest.raises(TooManyListsError):
        await h.new_list(anna)
    assert len(await h.service.lists_for(anna)) == MAX_LISTS_PER_USER
    await h.new_list(boris)  # the cap is per user


async def test_completion_is_recorded_and_bumps_the_list(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Milk")
    [milk] = await h.items.for_list(list_id)
    h.tick()

    change, item = await h.service.set_item_completed(actor=anna, item_id=milk.id, completed=True)

    [stored] = await h.items.for_list(list_id)
    assert (change.checklist.id, item.id, item.is_completed) == (list_id, milk.id, True)
    assert (stored.completed_by, stored.completed_at) == (anna.id, h.now)
    assert h.checklists.lists[list_id].updated_at == h.now


async def test_a_second_tick_keeps_the_first_ones_credit(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna, "Milk")
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))
    [milk] = await h.items.for_list(list_id)
    await h.service.set_item_completed(actor=anna, item_id=milk.id, completed=True)
    h.now = START + timedelta(minutes=1)
    commits = h.uow.commits

    change, _ = await h.service.set_item_completed(actor=boris, item_id=milk.id, completed=True)

    assert change.notify == []  # nothing changed, so there is nothing to tell
    assert h.uow.commits == commits + 1  # releases the list's lock
    [milk] = await h.items.for_list(list_id)
    assert (milk.completed_by, milk.completed_at, milk.updated_at) == (anna.id, START, START)
    assert h.checklists.lists[list_id].updated_at == START


async def test_items_of_other_peoples_lists_cannot_be_touched(h: Harness) -> None:
    """Callback data is forgeable: an item ID alone must not grant access."""
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna, "Milk")
    [milk] = await h.items.for_list(list_id)

    with pytest.raises(ItemNotFoundError):
        await h.service.set_item_completed(actor=boris, item_id=milk.id, completed=True)
    with pytest.raises(ItemNotFoundError):
        await h.service.remove_item(actor=boris, item_id=milk.id)
    assert (await h.items.for_list(list_id))[0].is_completed is False


async def test_remove_and_clear_completed(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Milk", "Bread", "Eggs")
    milk, bread, _ = await h.items.for_list(list_id)
    await h.service.set_item_completed(actor=anna, item_id=bread.id, completed=True)

    await h.service.remove_item(actor=anna, item_id=milk.id)
    _, cleared = await h.service.clear_completed(actor=anna, list_id=list_id)

    assert cleared == 1
    assert [item.title for item in await h.items.for_list(list_id)] == ["Eggs"]


async def test_editors_cannot_delete_a_list(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna, "Milk")
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))

    with pytest.raises(PermissionDeniedError):
        await h.service.delete_list(actor=boris, list_id=list_id)
    assert list_id in h.checklists.lists


async def test_owner_deletes_a_list_with_its_items(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Milk")

    deleted = await h.service.delete_list(actor=anna, list_id=list_id)

    assert deleted.checklist.id == list_id
    assert await h.service.lists_for(anna) == []
    assert await h.items.for_list(list_id) == []


async def test_deleting_a_shared_list_reports_the_other_members(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))

    deleted = await h.service.delete_list(actor=anna, list_id=list_id)

    assert [user.id for user in deleted.notify] == [boris.id]
    assert await h.service.lists_for(boris) == []


async def test_editors_work_with_items_and_rename(h: Harness) -> None:
    """The permission matrix: everything but managing the list is open to editors."""
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna, "Milk")
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))
    [milk] = await h.items.for_list(list_id)

    await h.service.add_items(actor=boris, list_id=list_id, titles=["Bread"])
    await h.service.set_item_completed(actor=boris, item_id=milk.id, completed=True)
    await h.service.rename_list(actor=boris, list_id=list_id, name="  Weekly   shop ")

    view = await h.service.view(actor=anna, list_id=list_id)
    assert view.checklist.name == "Weekly shop"
    assert [(i.title, i.completed_by) for i in view.items] == [("Milk", boris.id), ("Bread", None)]
    assert view.is_shared


async def test_renaming_to_the_same_name_changes_nothing(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))
    h.tick()
    commits = h.uow.commits

    change, previous_name = await h.service.rename_list(
        actor=anna, list_id=list_id, name="Groceries "
    )

    assert (change.notify, previous_name) == ([], "Groceries")
    assert h.uow.commits == commits + 1  # releases the list's lock
    assert h.checklists.lists[list_id].updated_at == START


async def test_changes_are_reported_to_the_other_members(h: Harness) -> None:
    anna, boris, carol = h.user(1, "Anna"), h.user(2, "Boris"), h.user(3, "Carol")
    list_id = await h.new_list(anna, "Milk", "Jam")
    for guest in (boris, carol):
        await h.checklists.add_member(
            ListMember.editor(list_id=list_id, user_id=guest.id, now=START)
        )
    milk, jam = await h.items.for_list(list_id)

    added, items = await h.service.add_items(actor=boris, list_id=list_id, titles=["Eggs"])
    ticked, _ = await h.service.set_item_completed(actor=boris, item_id=milk.id, completed=True)
    removed, gone = await h.service.remove_item(actor=boris, item_id=jam.id)
    cleared, _ = await h.service.clear_completed(actor=boris, list_id=list_id)
    renamed, previous_name = await h.service.rename_list(
        actor=boris, list_id=list_id, name="Pantry"
    )

    for change in (added, ticked, removed, cleared, renamed):
        assert {user.id for user in change.notify} == {anna.id, carol.id}
    assert ([item.title for item in items], gone.title) == (["Eggs"], "Jam")
    assert (renamed.checklist.name, previous_name) == ("Pantry", "Groceries")


async def test_changes_to_a_list_of_ones_own_tell_no_one(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Milk")
    [milk] = await h.items.for_list(list_id)

    change, _ = await h.service.set_item_completed(actor=anna, item_id=milk.id, completed=True)

    assert change.notify == []


async def test_clearing_when_nothing_is_done_tells_no_one(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna, "Milk")
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))

    change, cleared = await h.service.clear_completed(actor=anna, list_id=list_id)

    assert (change.notify, cleared) == ([], 0)
