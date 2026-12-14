"""Factory for the aiogram ``Bot`` client."""

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from pydantic import SecretStr


def create_bot(token: SecretStr) -> Bot:
    """Create the Telegram API client.

    Messages are sent as HTML by default, so any user-supplied text (list names, item titles,
    usernames) must be escaped before it is put into a message.
    """
    return Bot(
        token=token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
