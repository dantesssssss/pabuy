from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from checklist_bot.application.read_models import (
    KeyUse,
    ModelUsage,
    PhraseQueue,
    StoreDeals,
    UsageTotals,
)
from checklist_bot.application.services.dashboard_service import (
    PHRASES_SHOWN,
    RUN_OVERDUE_AFTER,
    DashboardService,
)
from checklist_bot.domain.entities import DealRun, ThankYouPhrase
from checklist_bot.domain.enums import Store
from checklist_bot.domain.exceptions import NotAdminError

# 13:00 in Warsaw, 04:00 in California: quota day 17 December.
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
TODAY = date(2026, 12, 17)
ADMIN = 42
TOTALS = UsageTotals(
    users=3,
    users_joined_this_week=1,
    users_active_today=1,
    users_active_this_week=2,
    lists=2,
    shopping_lists=1,
    shared_lists=1,
    lists_changed_this_week=1,
    open_items=5,
    completed_items=4,
)
STORES = [StoreDeals(store=Store.LIDL, leaflets=2, offers=300, lists=1)]


def a_run(started_at: datetime, **changes: Any) -> DealRun:
    defaults: dict[str, Any] = {
        "started_at": started_at,
        "finished_at": started_at + timedelta(minutes=2),
        "leaflets_imported": 1,
        "offers_imported": 40,
        "leaflets_deleted": 0,
        "leaflets_postponed": 0,
        "lists_matched": 1,
        "lists_postponed": 0,
        "lists_told": None,
        "quota_exhausted": False,
        "failures": [],
        "quota_day": TODAY,
        "model_requests": {},
        "keys_used_up": {},
    }
    return DealRun.record(**(defaults | changes))


class FakeDashboardRepository:
    def __init__(self) -> None:
        self.windows: list[tuple[datetime, datetime]] = []
        self.runs: list[DealRun] = []
        self.store_days: list[date] = []
        self.phrases: list[ThankYouPhrase] = []
        self.phrase_limits: list[int] = []

    async def usage_totals(self, *, day_ago: datetime, week_ago: datetime) -> UsageTotals:
        self.windows.append((day_ago, week_ago))
        return TOTALS

    async def recent_runs(self, limit: int) -> list[DealRun]:
        return sorted(self.runs, key=lambda run: run.started_at, reverse=True)[:limit]

    async def runs_on_quota_day(self, day: date) -> list[DealRun]:
        return [run for run in self.runs if run.quota_day == day]

    async def store_deals(self, today: date) -> list[StoreDeals]:
        self.store_days.append(today)
        return STORES

    async def muted_item_count(self) -> int:
        return 3

    async def pending_phrases(self, limit: int) -> list[ThankYouPhrase]:
        self.phrase_limits.append(limit)
        return self.phrases[:limit]

    async def pending_phrase_count(self) -> int:
        return len(self.phrases)


@pytest.fixture
def repository() -> FakeDashboardRepository:
    return FakeDashboardRepository()


@pytest.fixture
def service(repository: FakeDashboardRepository) -> DashboardService:
    return DashboardService(repository, admin_telegram_id=ADMIN, clock=lambda: NOW)


async def test_the_admin_sees_totals_of_the_last_day_and_week(
    service: DashboardService, repository: FakeDashboardRepository
) -> None:
    assert await service.usage(telegram_id=ADMIN) == TOTALS
    assert repository.windows == [(NOW - timedelta(days=1), NOW - timedelta(days=7))]


async def test_nobody_else_sees_anything(service: DashboardService) -> None:
    with pytest.raises(NotAdminError):
        await service.usage(telegram_id=7)
    with pytest.raises(NotAdminError):
        await service.deal_search(telegram_id=7, api_keys=1, bot_usage=None)
    with pytest.raises(NotAdminError):
        await service.phrase_queue(telegram_id=7)


async def test_without_an_admin_nobody_does() -> None:
    service = DashboardService(FakeDashboardRepository(), admin_telegram_id=None, clock=lambda: NOW)

    with pytest.raises(NotAdminError):
        await service.usage(telegram_id=ADMIN)


async def test_each_keys_use_today_adds_up_the_jobs_runs_and_the_bots_own_count(
    service: DashboardService, repository: FakeDashboardRepository
) -> None:
    used_up = NOW - timedelta(hours=1)
    repository.runs = [
        a_run(NOW - timedelta(days=1), quota_day=TODAY - timedelta(days=1), model_requests={1: 50}),
        a_run(NOW - timedelta(hours=4), model_requests={1: 20}),
        a_run(NOW - timedelta(hours=1), model_requests={1: 5, 2: 7}, keys_used_up={1: used_up}),
    ]
    bot = ModelUsage(day=TODAY, requests={2: 3}, used_up={})

    view = await service.deal_search(telegram_id=ADMIN, api_keys=3, bot_usage=bot)

    assert view.on
    assert view.quota_day == TODAY
    assert view.keys == [
        KeyUse(number=1, job_requests=25, bot_requests=0, used_up_at=used_up),
        KeyUse(number=2, job_requests=7, bot_requests=3, used_up_at=None),
        KeyUse(number=3, job_requests=0, bot_requests=0, used_up_at=None),
    ]
    assert [run.started_at for run in view.runs] == [
        NOW - timedelta(hours=1),
        NOW - timedelta(hours=4),
        NOW - timedelta(days=1),
    ]
    assert view.stores == STORES
    assert view.muted_items == 3
    assert repository.store_days == [TODAY]  # in Poland


async def test_the_bots_count_from_an_earlier_quota_day_is_left_out(
    service: DashboardService,
) -> None:
    yesterday = ModelUsage(
        day=TODAY - timedelta(days=1), requests={1: 9}, used_up={1: NOW - timedelta(days=1)}
    )

    view = await service.deal_search(telegram_id=ADMIN, api_keys=1, bot_usage=yesterday)

    assert view.keys == [KeyUse(number=1, job_requests=0, bot_requests=0, used_up_at=None)]


async def test_a_key_the_bot_saw_run_out_later_shows_that_time(
    service: DashboardService, repository: FakeDashboardRepository
) -> None:
    job_saw = NOW - timedelta(hours=3)
    bot_saw = NOW - timedelta(minutes=10)
    repository.runs = [a_run(NOW - timedelta(hours=3), keys_used_up={1: job_saw})]
    bot = ModelUsage(day=TODAY, requests={1: 1}, used_up={1: bot_saw})

    view = await service.deal_search(telegram_id=ADMIN, api_keys=1, bot_usage=bot)

    assert view.keys[0].used_up_at == bot_saw


async def test_the_job_is_overdue_a_day_and_a_bit_after_its_last_run_finished(
    service: DashboardService, repository: FakeDashboardRepository
) -> None:
    assert (await service.deal_search(telegram_id=ADMIN, api_keys=1, bot_usage=None)).overdue

    finished = NOW - RUN_OVERDUE_AFTER
    repository.runs = [a_run(finished - timedelta(minutes=2))]
    assert not (await service.deal_search(telegram_id=ADMIN, api_keys=1, bot_usage=None)).overdue

    repository.runs = [a_run(finished - timedelta(minutes=3))]
    assert (await service.deal_search(telegram_id=ADMIN, api_keys=1, bot_usage=None)).overdue


async def test_without_a_key_deal_search_is_off_and_never_overdue(
    service: DashboardService,
) -> None:
    view = await service.deal_search(telegram_id=ADMIN, api_keys=0, bot_usage=None)

    assert not view.on
    assert not view.overdue
    assert view.keys == []


async def test_the_admin_sees_how_many_phrases_wait_and_the_oldest(
    service: DashboardService, repository: FakeDashboardRepository
) -> None:
    repository.phrases = [
        ThankYouPhrase.suggest(text=f"Danke {n}", by=uuid4(), now=NOW - timedelta(hours=n))
        for n in range(PHRASES_SHOWN + 2)
    ]

    queue = await service.phrase_queue(telegram_id=ADMIN)

    assert queue == PhraseQueue(
        waiting=PHRASES_SHOWN + 2, oldest=repository.phrases[:PHRASES_SHOWN]
    )
    assert repository.phrase_limits == [PHRASES_SHOWN]
