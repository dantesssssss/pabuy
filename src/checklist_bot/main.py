"""Entry point and composition root: wires configuration, persistence and Telegram together.

``checklist-bot`` runs the bot. ``checklist-bot deals`` imports this week's store leaflets
once, matches the shopping lists that watch stores with their offers, messages their
members about new deals, and exits; checklist-bot-deals.timer runs it every morning on the
server.
"""

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import aiohttp
from aiogram.exceptions import TelegramUnauthorizedError
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.interfaces.deals import ItemMatcher
from checklist_bot.application.read_models import DealNotice, ModelUsage
from checklist_bot.application.services.deal_service import DealService, MatchReport
from checklist_bot.application.services.leaflet_import_service import (
    ImportReport,
    LeafletImportService,
)
from checklist_bot.config import Settings, get_settings
from checklist_bot.config.settings import DashboardSettings
from checklist_bot.domain.entities import DealRun
from checklist_bot.domain.entities.deal_run import model_quota_day
from checklist_bot.domain.entities.deals import deal_notices_due
from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.deals.gazetkowo import GazetkowoSource
from checklist_bot.infrastructure.deals.gemini import (
    MAX_ATTEMPTS,
    MAX_RETRY_DELAY_SECONDS,
    GeminiClient,
    GeminiItemMatcher,
    GeminiOfferExtractor,
    GeminiUsage,
)
from checklist_bot.infrastructure.persistence.database import (
    create_database_engine,
    create_session_factory,
)
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.deal_repository import (
    SqlAlchemyDealRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from checklist_bot.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from checklist_bot.presentation.telegram.bot import create_bot
from checklist_bot.presentation.telegram.deal_notices import send_deal_notices
from checklist_bot.presentation.telegram.dispatcher import (
    SHUTDOWN_GRACE_SECONDS,
    create_dispatcher,
)
from checklist_bot.presentation.telegram.health import (
    HeardFromTelegram,
    PollingHealth,
    start_health_page,
)
from checklist_bot.presentation.web.dashboard import (
    BotProcess,
    create_dashboard_app,
    read_deployed,
    start_dashboard,
)
from checklist_bot.presentation.web.problems import RecentProblems

logger = logging.getLogger(__name__)

# What deploy/update.sh deployed, in the service's working directory; absent elsewhere.
DEPLOYED_FILE = Path("DEPLOYED")

# Exit status after a configuration error (EX_CONFIG in sysexits.h). The systemd unit does not
# restart the bot after it (RestartPreventExitStatus): only fixing the configuration helps.
EXIT_CONFIG_ERROR = 78

# Generic on purpose: it names the program, not who runs it.
USER_AGENT = "checklist-bot"
# Gemini can take a minute or two on a busy free tier; gazetkowo answers in a second.
DEALS_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=300, connect=30)
# In the bot someone waits for the answer: give up sooner, and show the deals found before.
# A match of a few hundred offers takes about 3 seconds.
BOT_GEMINI_TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)
BOT_GEMINI_ATTEMPTS = 2
BOT_GEMINI_MAX_RETRY_DELAY = 10.0


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )


async def run(settings: Settings) -> None:
    """Build the object graph and long-poll Telegram until interrupted (Ctrl+C / SIGTERM)."""
    started_at = datetime.now(UTC)
    engine = create_database_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    bot = create_bot(settings.bot_token)
    async with AsyncExitStack() as resources:
        resources.push_async_callback(engine.dispose)
        matcher: ItemMatcher | None = None
        gemini_usage = GeminiUsage()
        if settings.gemini_api_keys:
            http = await resources.enter_async_context(
                aiohttp.ClientSession(
                    timeout=BOT_GEMINI_TIMEOUT, headers={"User-Agent": USER_AGENT}
                )
            )
            matcher = GeminiItemMatcher(
                gemini_client(
                    http,
                    settings,
                    max_attempts=BOT_GEMINI_ATTEMPTS,
                    max_retry_delay=BOT_GEMINI_MAX_RETRY_DELAY,
                    usage=gemini_usage,
                )
            )
        dashboard = settings.dashboard
        polling = PollingHealth()
        if settings.health_port is not None or dashboard is not None:
            bot.session.middleware(HeardFromTelegram(polling))
        health_page = "off"
        if settings.health_port is not None:
            try:
                runner = await start_health_page(polling, settings.health_port)
            except OSError as error:
                # The bot matters more than its health page: it runs without one.
                logger.warning("No health page on port %d: %s", settings.health_port, error)
            else:
                resources.push_async_callback(runner.cleanup)
                health_page = f"on port {settings.health_port}"
        dashboard_url = None
        if dashboard is not None:
            problems = RecentProblems()
            logging.getLogger().addHandler(problems)
            resources.callback(logging.getLogger().removeHandler, problems)
            process = BotProcess(
                started_at=started_at,
                polling=polling,
                problems=problems,
                deployed=await asyncio.to_thread(read_deployed, DEPLOYED_FILE),
                database_file=sqlite_file(settings.database_url),
                gemini_keys=len(settings.gemini_api_keys),
                gemini_usage=gemini_usage.counted,
            )
            dashboard_url = await serve_dashboard(
                resources, dashboard, settings, session_factory, process
            )
        dispatcher = create_dispatcher(
            session_factory=session_factory,
            item_matcher=matcher,
            admin_telegram_id=settings.admin_telegram_id,
            dashboard_url=dashboard_url,
        )
        logger.info(
            "Starting long polling (environment=%s, deal search %s, phrase suggestions %s, "
            "health page %s, dashboard %s)",
            settings.environment,
            "on" if matcher else "off",
            "on" if settings.admin_telegram_id else "off",
            health_page,
            "off" if dashboard is None or dashboard_url is None else f"on port {dashboard.port}",
        )
        # When polling stops, aiogram waits for updates still being handled (they may report
        # changes), runs the shutdown hooks (they deliver pending digests), then closes the
        # bot's HTTP session.
        await dispatcher.start_polling(bot, tasks_shutdown_timeout=SHUTDOWN_GRACE_SECONDS)


async def serve_dashboard(
    resources: AsyncExitStack,
    dashboard: DashboardSettings,
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    process: BotProcess,
) -> str | None:
    """Start the admin dashboard; its URL, or None if its port cannot be used. The bot
    matters more than its dashboard: it runs without one."""
    app = create_dashboard_app(
        session_factory=session_factory,
        bot_token=settings.bot_token.get_secret_value(),
        admin_telegram_id=dashboard.admin_telegram_id,
        process=process,
    )
    try:
        runner = await start_dashboard(app, dashboard.port)
    except OSError as error:
        logger.warning("No dashboard on port %d: %s", dashboard.port, error)
        return None
    resources.push_async_callback(runner.cleanup)
    return dashboard.url


def sqlite_file(database_url: str) -> Path | None:
    """The SQLite database's file, for the dashboard's size; None for other databases."""
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or url.database in (None, "", ":memory:"):
        return None
    return Path(url.database)


def gemini_client(
    http: aiohttp.ClientSession,
    settings: Settings,
    *,
    max_attempts: int = MAX_ATTEMPTS,
    max_retry_delay: float = MAX_RETRY_DELAY_SECONDS,
    usage: GeminiUsage | None = None,
) -> GeminiClient:
    return GeminiClient(
        http,
        api_keys=[key.get_secret_value() for key in settings.gemini_api_keys],
        model=settings.gemini_model,
        min_interval=settings.gemini_min_interval_seconds,
        max_attempts=max_attempts,
        max_retry_delay=max_retry_delay,
        usage=usage,
    )


async def run_deals(settings: Settings, stores: Sequence[Store] = tuple(Store)) -> int:
    """Import new store leaflets once, match the lists that are due with offers, and, from
    noon, tell their members about new deals.

    Returns the exit status: 1 if the import or matching failed, which alerts the admin.
    Gemini's used-up daily quota or its being too busy is no failure: the rest waits for the
    next run. Messages are best effort.
    """
    if not settings.gemini_api_keys:
        # Deal search is optional: a server without a key is configured, not broken.
        logger.info("Deal search is off: GEMINI_API_KEY is not set")
        return 0
    started_at = datetime.now(UTC)
    usage = GeminiUsage()
    engine = create_database_engine(settings.database_url)
    try:
        async with aiohttp.ClientSession(
            timeout=DEALS_HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT}
        ) as http:
            gemini = gemini_client(http, settings, usage=usage)
            async with create_session_factory(engine)() as session:
                deals = SqlAlchemyDealRepository(session)
                uow = SqlAlchemyUnitOfWork(session)
                importer = LeafletImportService(
                    deals,
                    uow,
                    source=GazetkowoSource(http),
                    extractor=GeminiOfferExtractor(gemini),
                )
                report = await importer.import_leaflets(stores)
                deal_service = DealService(
                    SqlAlchemyChecklistRepository(session),
                    SqlAlchemyItemRepository(session),
                    deals,
                    SqlAlchemyUserRepository(session),
                    uow,
                    matcher=GeminiItemMatcher(gemini),
                )
                matching = None
                if not report.quota_exhausted:
                    matching = await deal_service.match_lists()
                # Lists left unmatched (quota, failure) are told on a later run, and a run
                # before noon tells no one: its news waits, untold, for the one at noon.
                notices = (
                    await deal_service.new_deal_notices()
                    if deal_notices_due(datetime.now(UTC))
                    else None
                )
                await save_run(
                    deal_service, deal_run(started_at, report, matching, notices, usage.counted())
                )
    finally:
        await engine.dispose()

    if notices is None:
        logger.info("New-deal messages wait for the run at noon")
    else:
        # After the database is closed: Telegram is never called inside a transaction.
        bot = create_bot(settings.bot_token)
        try:
            messages = await send_deal_notices(bot, notices)
        finally:
            await bot.session.close()
        logger.info(
            "Told members of %d lists about new deals (%d messages)", len(notices), messages
        )

    for failure in report.failures:
        logger.error("Leaflet import failed: %s", failure)
    logger.info(
        "Imported %d leaflets with %d offers, deleted %d ended ones%s%s",
        len(report.imported),
        sum(count for _, count in report.imported),
        report.deleted,
        f"; {len(report.postponed)} wait for the next run, as Gemini was too busy"
        if report.postponed
        else "",
        "; stopped at Gemini's daily quota" if report.quota_exhausted else "",
    )
    if matching is None:
        return 1 if report.failures else 0
    for failure in matching.failures:
        logger.error("Matching failed: %s", failure)
    logger.info(
        "Matched %d lists with offers%s%s",
        matching.matched,
        f"; {matching.postponed} wait for a later run, as Gemini was too busy"
        if matching.postponed
        else "",
        "; stopped at Gemini's daily quota" if matching.quota_exhausted else "",
    )
    return 1 if report.failures or matching.failures else 0


async def save_run(deal_service: DealService, run: DealRun) -> None:
    """Save the run for the admin's dashboard, best effort: by now its lists count as told,
    so a failure here (the database busy too long, say) must not keep their messages back."""
    try:
        await deal_service.record_run(run)
    except SQLAlchemyError as error:
        logger.warning("Could not save this run for the dashboard: %s", type(error).__name__)


def deal_run(
    started_at: datetime,
    report: ImportReport,
    matching: MatchReport | None,
    notices: Sequence[DealNotice] | None,
    usage: ModelUsage | None,
) -> DealRun:
    """What a run of the deals job did, for the admin's dashboard."""
    return DealRun.record(
        started_at=started_at,
        finished_at=datetime.now(UTC),
        leaflets_imported=len(report.imported),
        offers_imported=sum(count for _, count in report.imported),
        leaflets_deleted=report.deleted,
        leaflets_postponed=len(report.postponed),
        lists_matched=0 if matching is None else matching.matched,
        lists_postponed=0 if matching is None else matching.postponed,
        lists_told=None if notices is None else len(notices),
        quota_exhausted=report.quota_exhausted
        or (matching is not None and matching.quota_exhausted),
        failures=[*report.failures, *([] if matching is None else matching.failures)],
        quota_day=model_quota_day(started_at) if usage is None else usage.day,
        model_requests={} if usage is None else usage.requests,
        keys_used_up={} if usage is None else usage.used_up,
    )


@dataclass(frozen=True, slots=True)
class Command:
    name: str  # "bot" or "deals"
    stores: tuple[Store, ...]


def parse_command(argv: Sequence[str]) -> Command:
    parser = argparse.ArgumentParser(prog="checklist-bot", description="The checklist bot.")
    parser.add_argument(
        "command",
        nargs="?",
        choices=["deals"],
        help="deals: import this week's store leaflets for deal search once, then exit",
    )
    parser.add_argument(
        "--store",
        action="append",
        choices=[store.value.lower() for store in Store],
        help="with deals: only this store's leaflets (repeatable; default: all)",
    )
    args = parser.parse_args(argv)
    if args.store and args.command != "deals":
        parser.error("--store goes with the deals command")
    stores = tuple(Store(name.upper()) for name in args.store) if args.store else tuple(Store)
    return Command(name=args.command or "bot", stores=stores)


def main(argv: Sequence[str] | None = None) -> None:
    command = parse_command(sys.argv[1:] if argv is None else argv)
    try:
        settings = get_settings()
    except ValidationError as error:
        # Which setting and why, never its value: it may be the bot token.
        problems = "; ".join(
            f"{'.'.join(map(str, problem['loc'])).upper()}: {problem['msg']}"
            for problem in error.errors()
        )
        print(f"Invalid configuration: {problems}", file=sys.stderr)
        sys.exit(EXIT_CONFIG_ERROR)
    configure_logging(settings.log_level)
    if command.name == "deals":
        sys.exit(asyncio.run(run_deals(settings, command.stores)))
    try:
        asyncio.run(run(settings))
    except TelegramUnauthorizedError:
        logger.critical(
            "Telegram rejected BOT_TOKEN. Set a valid token from @BotFather in .env "
            "(on a server: /etc/checklist-bot/env)."
        )
        sys.exit(EXIT_CONFIG_ERROR)


if __name__ == "__main__":
    main()
