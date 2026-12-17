"""The admin dashboard's totals against a real SQLite file."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.read_models import UsageTotals
from checklist_bot.domain.entities import Checklist, ListItem, ListMember, User
from checklist_bot.domain.enums import ListType
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.dashboard_repository import (
    SqlAlchemyDashboardRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)

type SessionFactory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
DAY_AGO = NOW - timedelta(days=1)
WEEK_AGO = NOW - timedelta(days=7)


async def user(
    session: AsyncSession, telegram_id: int, *, joined: datetime, seen: datetime | None
) -> User:
    made = User.register(telegram_id=telegram_id, first_name="U", username=None, now=joined)
    made.last_seen_at = seen
    await SqlAlchemyUserRepository(session).add(made)
    return made


async def a_list(
    session: AsyncSession, owner: User, list_type: ListType, *, changed: datetime
) -> Checklist:
    checklist = Checklist.create(name="L", list_type=list_type, owner_id=owner.id, now=changed)
    await SqlAlchemyChecklistRepository(session).add(
        checklist, ListMember.owner(list_id=checklist.id, user_id=owner.id, now=changed)
    )
    return checklist


async def test_totals_count_users_lists_and_items(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        anna = await user(
            session, 1, joined=NOW - timedelta(days=30), seen=NOW - timedelta(hours=2)
        )
        boris = await user(session, 2, joined=NOW - timedelta(days=2), seen=NOW - timedelta(days=3))
        await user(session, 3, joined=NOW - timedelta(days=1), seen=None)  # not seen since
        groceries = await a_list(session, anna, ListType.SHOPPING, changed=NOW - timedelta(days=1))
        await SqlAlchemyChecklistRepository(session).add_member(
            ListMember.editor(list_id=groceries.id, user_id=boris.id, now=NOW)
        )
        chores = await a_list(session, anna, ListType.TODO, changed=NOW - timedelta(days=10))
        items = [
            ListItem.create(list_id=groceries.id, title=title, position=n, now=NOW)
            for n, title in enumerate(["Mleko", "Chleb", "Kawa"], start=1)
        ]
        items[2].set_completed(True, by=anna.id, at=NOW)
        items.append(ListItem.create(list_id=chores.id, title="Pranie", position=1, now=NOW))
        await SqlAlchemyItemRepository(session).add_many(items)
        await session.flush()

        totals = await SqlAlchemyDashboardRepository(session).usage_totals(
            day_ago=DAY_AGO, week_ago=WEEK_AGO
        )

    assert totals == UsageTotals(
        users=3,
        users_joined_this_week=2,
        users_active_today=1,
        users_active_this_week=2,
        lists=2,
        shopping_lists=1,
        shared_lists=1,
        lists_changed_this_week=1,
        open_items=3,
        completed_items=1,
    )


async def test_an_empty_bot_counts_nothing(session_factory: SessionFactory) -> None:
    async with session_factory() as session:
        totals = await SqlAlchemyDashboardRepository(session).usage_totals(
            day_ago=DAY_AGO, week_ago=WEEK_AGO
        )

    assert totals == UsageTotals(
        users=0,
        users_joined_this_week=0,
        users_active_today=0,
        users_active_this_week=0,
        lists=0,
        shopping_lists=0,
        shared_lists=0,
        lists_changed_this_week=0,
        open_items=0,
        completed_items=0,
    )
