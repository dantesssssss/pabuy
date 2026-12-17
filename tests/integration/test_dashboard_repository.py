"""The admin dashboard's totals against a real SQLite file."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.read_models import StoreDeals, UsageTotals
from checklist_bot.domain.entities import (
    Checklist,
    DealRun,
    Leaflet,
    ListItem,
    ListMember,
    Offer,
    User,
)
from checklist_bot.domain.enums import ListType, Store
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.dashboard_repository import (
    SqlAlchemyDashboardRepository,
)
from checklist_bot.infrastructure.persistence.repositories.deal_repository import (
    SqlAlchemyDealRepository,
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


def a_run(started_at: datetime, quota_day: date, **changes: Any) -> DealRun:
    defaults: dict[str, Any] = {
        "started_at": started_at,
        "finished_at": started_at + timedelta(minutes=2),
        "leaflets_imported": 1,
        "offers_imported": 40,
        "leaflets_deleted": 0,
        "leaflets_postponed": 0,
        "lists_matched": 2,
        "lists_postponed": 0,
        "lists_told": None,
        "quota_exhausted": False,
        "failures": [],
        "quota_day": quota_day,
        "model_requests": {},
        "keys_used_up": {},
    }
    return DealRun.record(**(defaults | changes))


async def test_runs_are_read_back_newest_first_by_quota_day_and_forgotten_when_old(
    session_factory: SessionFactory,
) -> None:
    today, yesterday = date(2026, 12, 17), date(2026, 12, 16)
    morning = a_run(
        NOW - timedelta(hours=4),
        today,
        lists_told=3,
        quota_exhausted=True,
        failures=["LIDL: down"],
        model_requests={1: 20, 2: 4},
        keys_used_up={1: NOW - timedelta(hours=3, minutes=58)},
    )
    noon = a_run(NOW, today)
    old = a_run(NOW - timedelta(days=1), yesterday, model_requests={1: 50})
    async with session_factory() as session, session.begin():
        deals = SqlAlchemyDealRepository(session)
        for run in (morning, old, noon):
            await deals.add_run(run)

    async with session_factory() as session:
        dashboard = SqlAlchemyDashboardRepository(session)
        assert await dashboard.recent_runs(2) == [noon, morning]
        assert await dashboard.runs_on_quota_day(today) == [morning, noon]
        assert await dashboard.runs_on_quota_day(yesterday) == [old]

    async with session_factory() as session, session.begin():
        await SqlAlchemyDealRepository(session).delete_runs_before(NOW - timedelta(hours=4))

    async with session_factory() as session:
        assert await SqlAlchemyDashboardRepository(session).recent_runs(10) == [noon, morning]


async def test_store_deals_count_what_has_not_ended_and_the_lists_watching(
    session_factory: SessionFactory,
) -> None:
    today = date(2026, 12, 17)
    async with session_factory() as session, session.begin():
        owner = await user(session, 1, joined=NOW, seen=NOW)
        groceries = await a_list(session, owner, ListType.SHOPPING, changed=NOW)
        groceries.set_deal_stores((Store.LIDL, Store.HEBE), now=NOW)
        drinks = await a_list(session, owner, ListType.SHOPPING, changed=NOW)
        drinks.set_deal_stores((Store.LIDL,), now=NOW)
        checklists = SqlAlchemyChecklistRepository(session)
        await checklists.update(groceries)
        await checklists.update(drinks)
        await leaflet(session, Store.LIDL, "running", valid_until=today, offers=3)
        await leaflet(session, Store.LIDL, "ended", valid_until=today - timedelta(days=1), offers=5)
        await leaflet(
            session, Store.BIEDRONKA, "next week", valid_until=date(2026, 12, 27), offers=2
        )
        milk = ListItem.create(list_id=groceries.id, title="Mleko", position=1, now=NOW)
        await SqlAlchemyItemRepository(session).add_many([milk])
        await session.flush()
        await SqlAlchemyDealRepository(session).set_muted(milk.id, True, at=NOW)

    async with session_factory() as session:
        dashboard = SqlAlchemyDashboardRepository(session)
        stores = await dashboard.store_deals(today)
        muted = await dashboard.muted_item_count()

    assert stores == [
        StoreDeals(store=Store.LIDL, leaflets=1, offers=3, lists=2),
        StoreDeals(store=Store.BIEDRONKA, leaflets=1, offers=2, lists=0),
        StoreDeals(store=Store.AUCHAN, leaflets=0, offers=0, lists=0),
        StoreDeals(store=Store.ROSSMANN, leaflets=0, offers=0, lists=0),
        StoreDeals(store=Store.HEBE, leaflets=0, offers=0, lists=1),
    ]
    assert muted == 1


async def leaflet(
    session: AsyncSession, store: Store, name: str, *, valid_until: date, offers: int
) -> None:
    made = Leaflet.create(
        store=store,
        source_id=f"{store.value}-{name}",
        title=name,
        source_url="https://www.gazetkowo.pl/x",
        valid_from=valid_until - timedelta(days=6),
        valid_until=valid_until,
        now=NOW,
    )
    await SqlAlchemyDealRepository(session).save_leaflet(
        made,
        [
            Offer.create(
                leaflet=made,
                product=f"Product {n}",
                price_grosze=199,
                regular_price_grosze=None,
                promo=None,
                conditions=None,
                valid_from=None,
                valid_until=None,
                page=1,
            )
            for n in range(offers)
        ],
    )
