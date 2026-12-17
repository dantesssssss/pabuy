"""Callback data and inline keyboards for deal search: the stores screen and the Deals screen.

The screens are opened by ``ShowDeals`` and ``DealStores`` (keyboards/checklists.py). The
largest callback, ``SetDealStore``, is 47 bytes with the longest store name.
"""

from uuid import UUID

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from checklist_bot.application.read_models import DealMessagesView
from checklist_bot.domain.entities import Checklist
from checklist_bot.domain.enums import Store
from checklist_bot.presentation.telegram.keyboards.checklists import (
    DealStores,
    OpenList,
    ShowDeals,
)
from checklist_bot.presentation.telegram.texts import STORE_NAMES


class SetDealStore(CallbackData, prefix="dw"):
    """Carries whether to watch the store, not "toggle", so repeated taps are harmless."""

    list_id: UUID
    store: Store
    watch: bool


class TurnOffDeals(CallbackData, prefix="dx"):
    list_id: UUID


class ShowDealMessages(CallbackData, prefix="dm"):
    """The switches for which items new-deal messages name."""

    list_id: UUID


class SetDealMessages(CallbackData, prefix="dn"):
    """Turn messages about an item off or back on. The item's list comes from the database:
    two UUIDs would not fit in 64 bytes."""

    item_id: UUID
    on: bool


# Characters of an item's title on its switch; Telegram cuts long buttons anyway.
MAX_SWITCH_TITLE = 28


def stores_keyboard(checklist: Checklist) -> InlineKeyboardMarkup:
    list_id = checklist.id
    builder = InlineKeyboardBuilder()
    for store in Store:
        watched = store in checklist.deal_stores
        builder.button(
            text=f"{'✅' if watched else '⬜'} {STORE_NAMES[store]}",
            callback_data=SetDealStore(list_id=list_id, store=store, watch=not watched),
        )
    rows = [1] * len(Store)
    if checklist.deal_stores:
        builder.button(text="🏷 Show deals", callback_data=ShowDeals(list_id=list_id))
        builder.button(text="🚫 Turn off", callback_data=TurnOffDeals(list_id=list_id))
        rows.append(2)
    builder.button(text="⬅️ Back", callback_data=OpenList(list_id=list_id))
    rows.append(1)
    builder.adjust(*rows)
    return builder.as_markup()


def deals_keyboard(checklist: Checklist) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔔 Deal messages", callback_data=ShowDealMessages(list_id=checklist.id))
    builder.button(text="⚙️ Stores", callback_data=DealStores(list_id=checklist.id))
    builder.button(text="⬅️ Back", callback_data=OpenList(list_id=checklist.id))
    builder.adjust(1, 2)
    return builder.as_markup()


def deal_messages_keyboard(view: DealMessagesView) -> InlineKeyboardMarkup:
    """A switch per open item, two to a row (a list holds at most 50), then back."""
    builder = InlineKeyboardBuilder()
    for item in view.items:
        muted = item.id in view.muted
        title = item.title
        if len(title) > MAX_SWITCH_TITLE:
            title = f"{title[: MAX_SWITCH_TITLE - 1]}…"
        builder.button(
            text=f"{'🔕' if muted else '🔔'} {title}",
            callback_data=SetDealMessages(item_id=item.id, on=muted),
        )
    builder.button(text="⬅️ Back", callback_data=ShowDeals(list_id=view.checklist.id))
    pairs, odd = divmod(len(view.items), 2)
    builder.adjust(*([2] * pairs), *([1] * odd), 1)
    return builder.as_markup()


def notice_keyboard(list_id: UUID) -> InlineKeyboardMarkup:
    """Under a new-deals message."""
    builder = InlineKeyboardBuilder()
    builder.button(text="🏷 Show deals", callback_data=ShowDeals(list_id=list_id))
    builder.button(text="🔕 Mute items", callback_data=ShowDealMessages(list_id=list_id))
    builder.adjust(2)
    return builder.as_markup()


def back_keyboard(list_id: UUID) -> InlineKeyboardMarkup:
    """While deals are being looked for, or after that failed. A tap during the search is
    handled when it ends (one update per user at a time), and should the bot restart
    meanwhile, the button is still a way back to the list."""
    builder = InlineKeyboardBuilder()
    builder.button(text="⬅️ Back", callback_data=OpenList(list_id=list_id))
    return builder.as_markup()
