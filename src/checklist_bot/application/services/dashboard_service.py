"""The admin's dashboard: totals about the whole bot, for the admin only."""

from datetime import timedelta

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.repositories import DashboardRepository
from checklist_bot.application.read_models import (
    DealSearchView,
    KeyUse,
    ModelUsage,
    PhraseQueue,
    UsageTotals,
)
from checklist_bot.domain.entities.deal_run import model_quota_day
from checklist_bot.domain.entities.deals import store_date
from checklist_bot.domain.exceptions import NotAdminError

DAY = timedelta(days=1)
WEEK = timedelta(days=7)
RECENT_RUNS = 10
# Suggestions shown at once; deciding on them shows the next.
PHRASES_SHOWN = 20
# The job runs twice a day: a day and a bit without a finished run means it stopped.
RUN_OVERDUE_AFTER = timedelta(hours=26)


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

    async def phrase_queue(self, *, telegram_id: int) -> PhraseQueue:
        """Suggested thank-you phrases waiting for the admin, the oldest first."""
        self.require_admin(telegram_id)
        return PhraseQueue(
            waiting=await self._dashboard.pending_phrase_count(),
            oldest=await self._dashboard.pending_phrases(PHRASES_SHOWN),
        )

    async def deal_search(
        self, *, telegram_id: int, api_keys: int, bot_usage: ModelUsage | None
    ) -> DealSearchView:
        """The deals job's latest runs, the stores' offers, and each API key's use today.

        ``api_keys``: how many keys the server has; deal search is off without one.
        ``bot_usage``: the bot process's own requests (matching on demand), which the job's
        runs do not include."""
        self.require_admin(telegram_id)
        now = self._clock()
        day = model_quota_day(now)
        runs = await self._dashboard.recent_runs(RECENT_RUNS)
        job: dict[int, int] = {}
        used_up = {}
        for run in await self._dashboard.runs_on_quota_day(day):
            for number, count in run.model_requests.items():
                job[number] = job.get(number, 0) + count
            used_up.update(run.keys_used_up)
        bot = bot_usage.requests if bot_usage is not None and bot_usage.day == day else {}
        if bot_usage is not None and bot_usage.day == day:
            for number, at in bot_usage.used_up.items():
                used_up[number] = max(at, used_up.get(number, at))
        numbers = sorted(set(range(1, api_keys + 1)) | job.keys() | bot.keys())
        return DealSearchView(
            on=api_keys > 0,
            runs=runs,
            overdue=api_keys > 0 and (not runs or now - runs[0].finished_at > RUN_OVERDUE_AFTER),
            stores=await self._dashboard.store_deals(store_date(now)),
            muted_items=await self._dashboard.muted_item_count(),
            quota_day=day,
            keys=[
                KeyUse(
                    number=number,
                    job_requests=job.get(number, 0),
                    bot_requests=bot.get(number, 0),
                    used_up_at=used_up.get(number),
                )
                for number in numbers
            ],
        )
