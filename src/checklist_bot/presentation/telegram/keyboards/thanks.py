"""Callback data and inline keyboards for thanking whoever ticked items off.

The buttons name the person to thank by Telegram ID, as ``RemoveMember`` does: two UUIDs
would not fit in 64 bytes.
"""

from uuid import UUID

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from checklist_bot.application.read_models import Thanks
from checklist_bot.domain.entities import User
from checklist_bot.presentation.telegram.texts import display_name

NO_PHRASE = -1


class Thank(CallbackData, prefix="ty"):
    """Shows a thank-you in a random language, before anything is sent; with
    ``instead_of``, another one than that phrase. At most 57 bytes: phrase numbers have at
    most 4 digits (``APPROVED_PHRASES_FROM`` plus fewer than 9,000 approved)."""

    list_id: UUID
    telegram_id: int
    instead_of: int = NO_PHRASE


class SendThanks(CallbackData, prefix="tx"):
    """Sends the thank-you shown: the phrase numbered ``index``. At most 57 bytes, as above."""

    list_id: UUID
    telegram_id: int
    index: int


class WriteThanks(CallbackData, prefix="tw"):
    """Asks for a message of one's own; ``from_preview`` when tapped under a thank-you
    shown, rather than under the change message. At most 54 bytes."""

    list_id: UUID
    telegram_id: int
    from_preview: bool


def thanks_keyboard(list_id: UUID, author: User) -> InlineKeyboardMarkup:
    """Under a change message that reports a tick: thank its author."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🙏 Thank you", callback_data=Thank(list_id=list_id, telegram_id=author.telegram_id)
    )
    builder.button(
        text=f"✍️ Write to {display_name(author)}",
        callback_data=WriteThanks(
            list_id=list_id, telegram_id=author.telegram_id, from_preview=False
        ),
    )
    builder.adjust(2)
    return builder.as_markup()


def thanks_preview_keyboard(thanks: Thanks) -> InlineKeyboardMarkup:
    """Under a thank-you shown before sending."""
    list_id, telegram_id = thanks.checklist.id, thanks.recipient.telegram_id
    index = NO_PHRASE if thanks.index is None else thanks.index
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Send",
        callback_data=SendThanks(list_id=list_id, telegram_id=telegram_id, index=index),
    )
    builder.button(
        text="🎲 Another language",
        callback_data=Thank(list_id=list_id, telegram_id=telegram_id, instead_of=index),
    )
    builder.button(
        text="✍️ Write my own",
        callback_data=WriteThanks(list_id=list_id, telegram_id=telegram_id, from_preview=True),
    )
    builder.adjust(1, 2)
    return builder.as_markup()
