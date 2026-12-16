"""Callback data and inline keyboards for lists and items.

Callback data must fit in 64 bytes. A UUID packs to 32 hex characters, so each callback
carries at most one ID; the largest here (``SetItemDone``) is 39 bytes. View options travel in
the callback data, so rendering needs no stored state.
"""

from uuid import UUID

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from checklist_bot.application.read_models import ChecklistSummary, ChecklistView
from checklist_bot.domain.entities import ListItem
from checklist_bot.domain.enums import ListType, MemberRole
from checklist_bot.presentation.telegram.texts import (
    MAX_DONE_SHOWN,
    TYPE_ICONS,
    TYPE_LABELS,
    deal_mark,
    display_name,
)


class ShowLists(CallbackData, prefix="ls"):
    pass


class NewList(CallbackData, prefix="ln"):
    """Without a type: ask for one. With a type: ask for the name."""

    list_type: ListType | None = None


class OpenList(CallbackData, prefix="lo"):
    list_id: UUID
    show_done: bool = False
    editing: bool = False


class SetItemDone(CallbackData, prefix="id"):
    """Carries the state to set, not "toggle", so repeated taps are harmless."""

    item_id: UUID
    done: bool
    show_done: bool


class RemoveItem(CallbackData, prefix="ir"):
    item_id: UUID


class ClearDone(CallbackData, prefix="lc"):
    list_id: UUID


class DeleteList(CallbackData, prefix="ld"):
    list_id: UUID
    confirmed: bool


class RenameList(CallbackData, prefix="lr"):
    list_id: UUID


class ShowMembers(CallbackData, prefix="lm"):
    list_id: UUID


class ShowDeals(CallbackData, prefix="dv"):
    list_id: UUID


class DealStores(CallbackData, prefix="ds"):
    list_id: UUID


def overview_keyboard(summaries: list[ChecklistSummary]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for summary in summaries:
        label = (
            f"{TYPE_ICONS[summary.list_type]} {summary.name} · "
            f"{summary.done_items}/{summary.total_items}"
        )
        builder.button(text=label, callback_data=OpenList(list_id=summary.id))
    builder.button(text="➕ New list", callback_data=NewList())
    builder.adjust(1)
    return builder.as_markup()


def list_type_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for list_type in ListType:
        builder.button(
            text=f"{TYPE_ICONS[list_type]} {TYPE_LABELS[list_type]}",
            callback_data=NewList(list_type=list_type),
        )
    builder.button(text="Cancel", callback_data=ShowLists())
    builder.adjust(len(ListType), 1)
    return builder.as_markup()


def checklist_keyboard(
    view: ChecklistView, *, show_done: bool, editing: bool
) -> InlineKeyboardMarkup:
    if editing:
        return _editing_keyboard(view)

    list_id = view.checklist.id
    builder = InlineKeyboardBuilder()
    rows: list[int] = []

    for item in view.active_items:
        deal = view.deals.get(item.id)
        builder.button(
            text=f"☐ {item.title}" + (f" · 🏷 {deal_mark(deal)}" if deal else ""),
            callback_data=SetItemDone(item_id=item.id, done=True, show_done=show_done),
        )
        rows.append(1)
    if show_done:
        for item in view.recently_done(MAX_DONE_SHOWN):
            builder.button(
                text=f"☑ {_done_label(item, view)}",
                callback_data=SetItemDone(item_id=item.id, done=False, show_done=True),
            )
            rows.append(1)

    done_count = len(view.done_items)
    if done_count:
        if show_done:
            builder.button(text="🙈 Hide done", callback_data=OpenList(list_id=list_id))
            builder.button(text="🧹 Clear done", callback_data=ClearDone(list_id=list_id))
            rows.append(2)
        else:
            builder.button(
                text=f"👁 Show done ({done_count})",
                callback_data=OpenList(list_id=list_id, show_done=True),
            )
            rows.append(1)

    if view.deal_search and view.checklist.list_type is ListType.SHOPPING:
        if view.checklist.deal_stores:
            count = f" ({len(view.deals)})" if view.deals else ""
            builder.button(text=f"🏷 Deals{count}", callback_data=ShowDeals(list_id=list_id))
        else:
            builder.button(text="🏷 Find deals", callback_data=DealStores(list_id=list_id))
        rows.append(1)

    builder.button(text="✏️ Edit", callback_data=OpenList(list_id=list_id, editing=True))
    builder.button(text="👥 Members", callback_data=ShowMembers(list_id=list_id))
    builder.button(text="⬅️ Lists", callback_data=ShowLists())
    rows.append(3)

    builder.adjust(*rows)
    return builder.as_markup()


def delete_confirmation_keyboard(list_id: UUID) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🗑 Yes, delete", callback_data=DeleteList(list_id=list_id, confirmed=True))
    builder.button(text="Cancel", callback_data=OpenList(list_id=list_id, editing=True))
    builder.adjust(2)
    return builder.as_markup()


def _editing_keyboard(view: ChecklistView) -> InlineKeyboardMarkup:
    list_id = view.checklist.id
    builder = InlineKeyboardBuilder()
    rows: list[int] = []
    for item in [*view.active_items, *view.recently_done(MAX_DONE_SHOWN)]:
        builder.button(text=f"❌ {item.title}", callback_data=RemoveItem(item_id=item.id))
        rows.append(1)
    builder.button(text="🏷 Rename", callback_data=RenameList(list_id=list_id))
    # Only owners may delete; the service enforces this, the button just isn't offered.
    is_owner = view.role is MemberRole.OWNER
    if is_owner:
        builder.button(
            text="🗑 Delete list", callback_data=DeleteList(list_id=list_id, confirmed=False)
        )
    rows.append(2 if is_owner else 1)
    builder.button(text="✔️ Done", callback_data=OpenList(list_id=list_id))
    rows.append(1)
    builder.adjust(*rows)
    return builder.as_markup()


def _done_label(item: ListItem, view: ChecklistView) -> str:
    """Name who completed the item, but only on shared lists."""
    completer = view.members.get(item.completed_by) if item.completed_by else None
    if view.is_shared and completer is not None:
        return f"{item.title} · {display_name(completer)}"
    return item.title
