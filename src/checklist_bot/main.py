"""Entry point and composition root: wires configuration, persistence and Telegram together."""

import asyncio
import logging
import sys

from aiogram.exceptions import TelegramUnauthorizedError
from pydantic import ValidationError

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

# Exit status after a configuration error (EX_CONFIG in sysexits.h). The systemd unit does not
# restart the bot after it (RestartPreventExitStatus): only fixing the configuration helps.
EXIT_CONFIG_ERROR = 78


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
