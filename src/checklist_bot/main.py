"""Entry point and composition root: wires configuration, persistence and Telegram together.

``checklist-bot`` runs the bot. ``checklist-bot deals`` imports this week's store leaflets
once and exits; checklist-bot-deals.timer runs it every morning on the server.
"""

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass

import aiohttp
from aiogram.exceptions import TelegramUnauthorizedError
from pydantic import ValidationError

from checklist_bot.application.services.leaflet_import_service import LeafletImportService
from checklist_bot.config import Settings, get_settings
from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.deals.gazetkowo import GazetkowoSource
from checklist_bot.infrastructure.deals.gemini import GeminiClient, GeminiOfferExtractor
from checklist_bot.infrastructure.persistence.database import (
    create_database_engine,
    create_session_factory,
)
from checklist_bot.infrastructure.persistence.repositories.deal_repository import (
    SqlAlchemyDealRepository,
)
from checklist_bot.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from checklist_bot.presentation.telegram.bot import create_bot
from checklist_bot.presentation.telegram.dispatcher import (
    SHUTDOWN_GRACE_SECONDS,
    create_dispatcher,
)

logger = logging.getLogger(__name__)

# Exit status after a configuration error (EX_CONFIG in sysexits.h). The systemd unit does not
# restart the bot after it (RestartPreventExitStatus): only fixing the configuration helps.
EXIT_CONFIG_ERROR = 78

# Generic on purpose: it names the program, not who runs it.
USER_AGENT = "checklist-bot"
# Gemini can take a minute or two on a busy free tier; gazetkowo answers in a second.
DEALS_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=300, connect=30)


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )


async def run(settings: Settings) -> None:
    """Build the object graph and long-poll Telegram until interrupted (Ctrl+C / SIGTERM)."""
    engine = create_database_engine(settings.database_url)
    bot = create_bot(settings.bot_token)
    dispatcher = create_dispatcher(session_factory=create_session_factory(engine))

    logger.info("Starting long polling (environment=%s)", settings.environment)
    try:
        # When polling stops, aiogram waits for updates still being handled (they may report
        # changes), runs the shutdown hooks (they deliver pending digests), then closes the
        # bot's HTTP session.
        await dispatcher.start_polling(bot, tasks_shutdown_timeout=SHUTDOWN_GRACE_SECONDS)
    finally:
        await engine.dispose()


async def run_deals(settings: Settings, stores: Sequence[Store] = tuple(Store)) -> int:
    """Import new store leaflets once. Returns the exit status: 1 if anything failed."""
    if settings.gemini_api_key is None:
        # Deal search is optional: a server without a key is configured, not broken.
        logger.info("Deal search is off: GEMINI_API_KEY is not set")
        return 0
    engine = create_database_engine(settings.database_url)
    try:
        async with aiohttp.ClientSession(
            timeout=DEALS_HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT}
        ) as http:
            gemini = GeminiClient(
                http,
                api_key=settings.gemini_api_key.get_secret_value(),
                model=settings.gemini_model,
                min_interval=settings.gemini_min_interval_seconds,
            )
            async with create_session_factory(engine)() as session:
                service = LeafletImportService(
                    SqlAlchemyDealRepository(session),
                    SqlAlchemyUnitOfWork(session),
                    source=GazetkowoSource(http),
                    extractor=GeminiOfferExtractor(gemini),
                )
                report = await service.import_leaflets(stores)
    finally:
        await engine.dispose()

    for failure in report.failures:
        logger.error("Leaflet import failed: %s", failure)
    logger.info(
        "Imported %d leaflets with %d offers, deleted %d ended ones%s",
        len(report.imported),
        sum(count for _, count in report.imported),
        report.deleted,
        "; stopped at Gemini's daily quota" if report.quota_exhausted else "",
    )
    return 1 if report.failures else 0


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
