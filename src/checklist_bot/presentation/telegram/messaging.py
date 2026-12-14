"""Updating the message a callback button belongs to."""

import logging

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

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
