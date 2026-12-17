from datetime import UTC, datetime, timedelta

import pytest

from checklist_bot.application.read_models import UsageTotals
from checklist_bot.application.services.dashboard_service import DashboardService
from checklist_bot.domain.exceptions import NotAdminError

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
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


class FakeDashboardRepository:
    def __init__(self) -> None:
        self.windows: list[tuple[datetime, datetime]] = []

    async def usage_totals(self, *, day_ago: datetime, week_ago: datetime) -> UsageTotals:
        self.windows.append((day_ago, week_ago))
        return TOTALS


async def test_the_admin_sees_totals_of_the_last_day_and_week() -> None:
    repository = FakeDashboardRepository()
    service = DashboardService(repository, admin_telegram_id=ADMIN, clock=lambda: NOW)

    assert await service.usage(telegram_id=ADMIN) == TOTALS
    assert repository.windows == [(NOW - timedelta(days=1), NOW - timedelta(days=7))]


@pytest.mark.parametrize("admin", [ADMIN, None])
async def test_nobody_else_sees_them(admin: int | None) -> None:
    repository = FakeDashboardRepository()
    service = DashboardService(repository, admin_telegram_id=admin, clock=lambda: NOW)

    with pytest.raises(NotAdminError):
        await service.usage(telegram_id=43)
    assert repository.windows == []
