"""Callback data and inline keyboards for members and invitations."""

from uuid import UUID

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from checklist_bot.application.read_models import MembersView
from checklist_bot.domain.entities import MAX_MEMBERS_PER_LIST
from checklist_bot.domain.enums import MemberRole
from checklist_bot.presentation.telegram.keyboards.checklists import OpenList, ShowMembers
from checklist_bot.presentation.telegram.texts import display_name


class CreateInvitation(CallbackData, prefix="mi"):
    list_id: UUID


class RemoveMember(CallbackData, prefix="mr"):
    """Names the member by Telegram ID: two UUIDs would not fit in 64 bytes. At most 54."""

    list_id: UUID
    telegram_id: int
    confirmed: bool


class LeaveList(CallbackData, prefix="ml"):
    list_id: UUID
    confirmed: bool


class AcceptInvitation(CallbackData, prefix="ia"):
    """Carries the token, so accepting re-checks the invitation from scratch. 46 bytes."""

    token: str


class DeclineInvitation(CallbackData, prefix="ix"):
    pass


def members_keyboard(view: MembersView) -> InlineKeyboardMarkup:
    list_id = view.checklist.id
    builder = InlineKeyboardBuilder()
    # Owner-only buttons are just not offered to editors; the service enforces the rules.
    if view.role is MemberRole.OWNER:
        if len(view.members) < MAX_MEMBERS_PER_LIST:
            builder.button(
                text="🔗 Invite someone", callback_data=CreateInvitation(list_id=list_id)
            )
        for entry in view.members:
            if entry.role is not MemberRole.OWNER:
                builder.button(
                    text=f"❌ Remove {display_name(entry.user)}",
                    callback_data=RemoveMember(
                        list_id=list_id, telegram_id=entry.user.telegram_id, confirmed=False
                    ),
                )
    else:
        builder.button(
            text="🚪 Leave list", callback_data=LeaveList(list_id=list_id, confirmed=False)
        )
    builder.button(text="⬅️ Back", callback_data=OpenList(list_id=list_id))
    builder.adjust(1)
    return builder.as_markup()


def remove_confirmation_keyboard(list_id: UUID, telegram_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="❌ Yes, remove",
        callback_data=RemoveMember(list_id=list_id, telegram_id=telegram_id, confirmed=True),
    )
    builder.button(text="Cancel", callback_data=ShowMembers(list_id=list_id))
    builder.adjust(2)
    return builder.as_markup()


def leave_confirmation_keyboard(list_id: UUID) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🚪 Yes, leave", callback_data=LeaveList(list_id=list_id, confirmed=True))
    builder.button(text="Cancel", callback_data=ShowMembers(list_id=list_id))
    builder.adjust(2)
    return builder.as_markup()


def invitation_keyboard(token: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Join", callback_data=AcceptInvitation(token=token))
    builder.button(text="No thanks", callback_data=DeclineInvitation())
    builder.adjust(2)
    return builder.as_markup()
