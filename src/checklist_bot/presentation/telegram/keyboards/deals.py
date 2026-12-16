"""Callback data and inline keyboards for deal search: the stores screen and the Deals screen.

The screens are opened by ``ShowDeals`` and ``DealStores`` (keyboards/checklists.py). The
largest callback, ``SetDealStore``, is 47 bytes with the longest store name.
"""

from uuid import UUID

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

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
    builder.button(text="⚙️ Stores", callback_data=DealStores(list_id=checklist.id))
    builder.button(text="⬅️ Back", callback_data=OpenList(list_id=checklist.id))
    builder.adjust(2)
    return builder.as_markup()


def notice_keyboard(list_id: UUID) -> InlineKeyboardMarkup:
    """Under a new-deals message."""
    builder = InlineKeyboardBuilder()
    builder.button(text="🏷 Show deals", callback_data=ShowDeals(list_id=list_id))
    return builder.as_markup()


def back_keyboard(list_id: UUID) -> InlineKeyboardMarkup:
    """While deals are being looked for, or after that failed. A tap during the search is
    handled when it ends (one update per user at a time), and should the bot restart
    meanwhile, the button is still a way back to the list."""
    builder = InlineKeyboardBuilder()
    builder.button(text="⬅️ Back", callback_data=OpenList(list_id=list_id))
    return builder.as_markup()
