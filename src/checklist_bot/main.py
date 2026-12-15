"""Entry point and composition root: wires configuration, persistence and Telegram together."""

import asyncio
import logging
import sys

from aiogram.exceptions import TelegramUnauthorizedError

from checklist_bot.config import Settings, get_settings
from checklist_bot.infrastructure.persistence.database import (
    create_database_engine,
    create_session_factory,
)
from checklist_bot.presentation.telegram.bot import create_bot
from checklist_bot.presentation.telegram.dispatcher import (
    SHUTDOWN_GRACE_SECONDS,
    create_dispatcher,
)

logger = logging.getLogger(__name__)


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


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        asyncio.run(run(settings))
    except TelegramUnauthorizedError:
        logger.critical("Telegram rejected BOT_TOKEN. Set a valid token from @BotFather in .env.")
        sys.exit(1)


if __name__ == "__main__":
    main()
