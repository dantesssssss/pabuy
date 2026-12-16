"""Sending and updating messages: the tapped message, and notices to other users."""

import asyncio
import logging
from collections.abc import Iterable

from aiogram import Bot
from aiogram.exceptions import AiogramError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from checklist_bot.domain.entities import User

logger = logging.getLogger(__name__)


async def edit_or_send(
    callback: CallbackQuery, text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> None:
    """Show ``text`` in place of the callback's message, or as a new message if that fails.

    Editing fails when the content is unchanged (ignored), or when the message is too old or
    was deleted (a fresh message is sent instead).
    """
    message = callback.message
    if isinstance(message, Message):
        try:
            await message.edit_text(text, reply_markup=reply_markup)
        except TelegramBadRequest as error:
            if "message is not modified" in error.message:
                return
            logger.info("Could not edit message %s: %s", message.message_id, error.message)
        else:
            return

    bot = callback.bot
    if bot is None:  # pragma: no cover - aiogram always binds the bot to incoming updates
        msg = "Callback query is not bound to a bot"
        raise RuntimeError(msg)
    # In a private chat the chat ID equals the user's ID.
    await bot.send_message(callback.from_user.id, text, reply_markup=reply_markup)


async def notify(
    bot: Bot,
    users: Iterable[User],
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Tell other users about a change, after it was committed.

    Best effort: a user who blocked the bot (or never pressed Start) cannot be messaged, and
    that must not fail the request of the user who made the change.
    """
    for user in users:
        try:
            try:
                await bot.send_message(user.telegram_id, text, reply_markup=reply_markup)
            except TelegramRetryAfter as error:
                # Too many messages to that chat (change digests share it): wait, try once more.
                await asyncio.sleep(error.retry_after)
                await bot.send_message(user.telegram_id, text, reply_markup=reply_markup)
        except AiogramError as error:  # also a garbled response, not only an API error
            logger.info("Could not notify user %s: %s", user.id, describe(error))


def describe(error: AiogramError) -> str:
    """The error's kind and Telegram's description, for logs: never a whole response body."""
    return f"{type(error).__name__}: {getattr(error, 'message', '')}"
