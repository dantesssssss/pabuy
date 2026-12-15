from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.domain.entities import Checklist, ListItem, ListMember, User
from checklist_bot.domain.enums import ListType, MemberRole
from checklist_bot.infrastructure.persistence.models import (
    ChecklistModel,
    ListItemModel,
    ListMemberModel,
)
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)

type SessionFactory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


async def add_user(session: AsyncSession, telegram_id: int) -> User:
    user = User.register(telegram_id=telegram_id, first_name="U", username=None, now=NOW)
    await SqlAlchemyUserRepository(session).add(user)
    return user


async def add_list(
    session: AsyncSession, owner: User, name: str = "Groceries", *, now: datetime = NOW
) -> Checklist:
    checklist = Checklist.create(name=name, list_type=ListType.SHOPPING, owner_id=owner.id, now=now)
    owner_member = ListMember.owner(list_id=checklist.id, user_id=owner.id, now=now)
    await SqlAlchemyChecklistRepository(session).add(checklist, owner_member)
    return checklist


async def add_items(session: AsyncSession, checklist: Checklist, *titles: str) -> list[ListItem]:
    items = [
        ListItem.create(list_id=checklist.id, title=title, position=n, now=NOW)
        for n, title in enumerate(titles, start=1)
    ]
    await SqlAlchemyItemRepository(session).add_many(items)
    return items


async def test_summaries_count_items_and_put_recent_lists_first(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        anna, boris = await add_user(session, 1), await add_user(session, 2)
        older = await add_list(session, anna, "Older")
        newer = await add_list(session, anna, "Newer", now=NOW + timedelta(hours=1))
        await add_list(session, boris, "Not Anna's")
        [milk, _] = await add_items(session, newer, "Milk", "Bread")
        milk.set_completed(True, by=anna.id, at=NOW)
        await SqlAlchemyItemRepository(session).update(milk)

    async with session_factory() as session:
        summaries = await SqlAlchemyChecklistRepository(session).summaries_for_user(anna.id)

    assert [(s.name, s.total_items, s.done_items, s.role) for s in summaries] == [
        ("Newer", 2, 1, MemberRole.OWNER),
        ("Older", 0, 0, MemberRole.OWNER),
    ]
    assert summaries[1].id == older.id


async def test_items_round_trip_in_position_order(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        anna = await add_user(session, 1)
        checklist = await add_list(session, anna)
        milk, bread = await add_items(session, checklist, "Milk", "Bread")
        bread.set_completed(True, by=anna.id, at=NOW)
        await SqlAlchemyItemRepository(session).update(bread)

    async with session_factory() as session:
        items = SqlAlchemyItemRepository(session)
        assert await items.for_list(checklist.id) == [milk, bread]
        assert await items.count_active(checklist.id) == 1
        assert await items.max_position(checklist.id) == 2
        assert await items.max_position(uuid4()) == 0


async def test_deleting_a_list_removes_its_members_and_items(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        anna = await add_user(session, 1)
        checklist = await add_list(session, anna)
        await add_items(session, checklist, "Milk")

    async with session_factory() as session, session.begin():
        await SqlAlchemyChecklistRepository(session).delete(checklist.id)

    async with session_factory() as session:
        for model in (ListItemModel, ListMemberModel):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


async def test_delete_completed_only_removes_completed_items(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        anna = await add_user(session, 1)
        checklist = await add_list(session, anna)
        milk, _ = await add_items(session, checklist, "Milk", "Bread")
        milk.set_completed(True, by=anna.id, at=NOW)
        items = SqlAlchemyItemRepository(session)
        await items.update(milk)

        assert await items.delete_completed(checklist.id) == 1
        assert [item.title for item in await items.for_list(checklist.id)] == ["Bread"]


async def test_a_list_has_at_most_one_owner(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        anna, boris = await add_user(session, 1), await add_user(session, 2)
        checklist = await add_list(session, anna)
        session.add(
            ListMemberModel(
                list_id=checklist.id, user_id=boris.id, role=MemberRole.EDITOR, joined_at=NOW
            )
        )
        await session.flush()  # an editor is fine

        session.add(
            ListMemberModel(
                list_id=checklist.id,
                user_id=(await add_user(session, 3)).id,
                role=MemberRole.OWNER,
                joined_at=NOW,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()


async def test_database_rejects_inconsistent_completion(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        anna = await add_user(session, 1)
        checklist = await add_list(session, anna)
        session.add(
            ListItemModel(
                id=uuid4(),
                list_id=checklist.id,
                title="Milk",
                position=1,
                is_completed=True,
                completed_by=anna.id,
                completed_at=None,  # completed but no time: violates the CHECK
                created_at=NOW,
                updated_at=NOW,
            )
        )
        with pytest.raises(IntegrityError, match="completion_consistent"):
            await session.flush()


async def test_an_item_is_read_as_stored_now(session_factory: SessionFactory) -> None:
    """Services re-read an item under the list's lock; a copy the session cached earlier in
    the request would hide another member's change."""
    async with session_factory() as session, session.begin():
        checklist = await add_list(session, await add_user(session, 1))
        [milk] = await add_items(session, checklist, "Milk")

    async with session_factory() as mine:
        cached = await mine.get(ListItemModel, milk.id)  # held, so the session keeps it
        async with session_factory() as theirs, theirs.begin():
            await theirs.execute(
                update(ListItemModel).where(ListItemModel.id == milk.id).values(title="Oat milk")
            )

        item = await SqlAlchemyItemRepository(mine).get(milk.id)

    assert cached is not None
    assert item is not None
    assert item.title == "Oat milk"


async def test_a_membership_and_a_list_are_read_as_stored_now(
    session_factory: SessionFactory,
) -> None:
    """Checks repeated under the list's lock must see a removal or rename that another
    member committed after this request first read them."""
    async with session_factory() as session, session.begin():
        anna, boris = await add_user(session, 1), await add_user(session, 2)
        checklist = await add_list(session, anna)
        await SqlAlchemyChecklistRepository(session).add_member(
            ListMember.editor(list_id=checklist.id, user_id=boris.id, now=NOW)
        )

    async with session_factory() as mine:
        repository = SqlAlchemyChecklistRepository(mine)
        assert await repository.get_member(checklist.id, boris.id) is not None
        cached = (
            await mine.get(ListMemberModel, (checklist.id, boris.id)),
            await mine.get(ChecklistModel, checklist.id),
        )  # held, so the session keeps them
        async with session_factory() as theirs, theirs.begin():
            await SqlAlchemyChecklistRepository(theirs).remove_member(checklist.id, boris.id)
            await theirs.execute(
                update(ChecklistModel)
                .where(ChecklistModel.id == checklist.id)
                .values(name="Pantry")
            )

        member = await repository.get_member(checklist.id, boris.id)
        current = await repository.get(checklist.id)

    assert all(model is not None for model in cached)
    assert member is None
    assert current is not None
    assert current.name == "Pantry"
