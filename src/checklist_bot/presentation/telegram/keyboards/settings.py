"""Callback data and inline keyboards for /settings and suggested thank-you phrases."""

from uuid import UUID

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from checklist_bot.application.read_models import SettingsView


class SuggestPhrase(CallbackData, prefix="sp"):
    """Asks for a thank-you phrase to suggest."""


class ReviewPhrases(CallbackData, prefix="rv"):
    """For the admin: shows the suggestion waiting longest."""


class DecidePhrase(CallbackData, prefix="pr"):
    """For the admin: adds the suggestion, or rejects it. At most 37 bytes."""

    phrase_id: UUID
    approve: bool


def settings_keyboard(
    view: SettingsView, dashboard_url: str | None = None
) -> InlineKeyboardMarkup | None:
    """``dashboard_url``: the admin dashboard's, when it is on; only the admin gets it."""
    builder = InlineKeyboardBuilder()
    dashboard = dashboard_url is not None and view.for_admin
    if dashboard_url is not None and view.for_admin:
        builder.button(text="📊 Dashboard", web_app=WebAppInfo(url=dashboard_url))
    if view.can_suggest:
        builder.button(text="💛 Suggest a thank-you", callback_data=SuggestPhrase())
    if view.pending:
        builder.button(
            text=f"📋 Review suggestions ({view.pending})", callback_data=ReviewPhrases()
        )
    builder.adjust(1)
    return builder.as_markup() if dashboard or view.can_suggest or view.pending else None


def suggestion_keyboard(phrase_id: UUID) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Add", callback_data=DecidePhrase(phrase_id=phrase_id, approve=True))
    builder.button(text="❌ Reject", callback_data=DecidePhrase(phrase_id=phrase_id, approve=False))
    builder.adjust(2)
    return builder.as_markup()


def next_suggestion_keyboard(pending: int) -> InlineKeyboardMarkup | None:
    """After a decision: on to the next suggestion, if one is waiting."""
    if not pending:
        return None
    builder = InlineKeyboardBuilder()
    builder.button(text="📋 Next suggestion", callback_data=ReviewPhrases())
    return builder.as_markup()
