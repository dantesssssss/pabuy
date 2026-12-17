"""The admin's dashboard: totals about the whole bot, for the admin only."""

from datetime import timedelta

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.repositories import DashboardRepository
from checklist_bot.application.read_models import UsageTotals
from checklist_bot.domain.exceptions import NotAdminError

DAY = timedelta(days=1)
WEEK = timedelta(days=7)


class DashboardService:
    def __init__(
        self,
        dashboard: DashboardRepository,
        *,
        admin_telegram_id: int | None,
        clock: Clock = utc_now,
    ) -> None:
        """``admin_telegram_id``: ``ALERT_CHAT_ID``, the one person who may see it."""
        self._dashboard = dashboard
        self._admin = admin_telegram_id
        self._clock = clock

    def require_admin(self, telegram_id: int) -> None:
        """Raises ``NotAdminError`` for anyone but the admin, and for everyone without one."""
        if self._admin is None or telegram_id != self._admin:
            raise NotAdminError

    async def usage(self, *, telegram_id: int) -> UsageTotals:
        self.require_admin(telegram_id)
        now = self._clock()
        return await self._dashboard.usage_totals(day_ago=now - DAY, week_ago=now - WEEK)
