"""Members of a list: who is in it, removing members, leaving."""

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.application.services.membership_service import MembershipService
from checklist_bot.domain.entities import User
from checklist_bot.presentation.telegram.active_list import forget_active_list
from checklist_bot.presentation.telegram.digests import ChangeDigests
from checklist_bot.presentation.telegram.keyboards.checklists import ShowMembers, overview_keyboard
from checklist_bot.presentation.telegram.keyboards.members import (
    LeaveList,
    RemoveMember,
    leave_confirmation_keyboard,
    members_keyboard,
    remove_confirmation_keyboard,
)
from checklist_bot.presentation.telegram.messaging import edit_or_send, notify
from checklist_bot.presentation.telegram.texts import (
    confirm_leave_text,
    confirm_remove_text,
    display_name,
    left_notice,
    left_text,
    members_text,
    overview_text,
    removed_notice,
)


def create_router() -> Router:
    router = Router(name="members")
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    router.callback_query.register(show_members, ShowMembers.filter())
    router.callback_query.register(remove_member, RemoveMember.filter())
    router.callback_query.register(leave_list, LeaveList.filter())
    return router


async def show_members(
    callback: CallbackQuery,
    callback_data: ShowMembers,
    current_user: User,
    membership_service: MembershipService,
) -> None:
    view = await membership_service.members(actor=current_user, list_id=callback_data.list_id)
    await edit_or_send(callback, members_text(view), members_keyboard(view))
    await callback.answer()


async def remove_member(
    callback: CallbackQuery,
    callback_data: RemoveMember,
    bot: Bot,
    current_user: User,
    membership_service: MembershipService,
    change_digests: ChangeDigests,
) -> None:
    list_id, telegram_id = callback_data.list_id, callback_data.telegram_id
    if not callback_data.confirmed:
        checklist, target = await membership_service.member_to_remove(
            actor=current_user, list_id=list_id, telegram_id=telegram_id
        )
        await edit_or_send(
            callback,
            confirm_remove_text(target, checklist),
            remove_confirmation_keyboard(list_id, telegram_id),
        )
        await callback.answer()
        return

    change = await membership_service.remove_member(
        actor=current_user, list_id=list_id, telegram_id=telegram_id
    )
    [removed] = change.notify
    change_digests.forget(list_id, removed)
    try:
        view = await membership_service.members(actor=current_user, list_id=list_id)
        await edit_or_send(callback, members_text(view), members_keyboard(view))
        await callback.answer(f"Removed {display_name(removed)}.")
    finally:
        # In `finally`: a failed reply must not keep them from being told.
        await notify(bot, change.notify, removed_notice(current_user, change.checklist))


async def leave_list(
    callback: CallbackQuery,
    callback_data: LeaveList,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    membership_service: MembershipService,
    checklist_service: ChecklistService,
    change_digests: ChangeDigests,
) -> None:
    list_id = callback_data.list_id
    if not callback_data.confirmed:
        view = await membership_service.members(actor=current_user, list_id=list_id)
        await edit_or_send(
            callback, confirm_leave_text(view.checklist), leave_confirmation_keyboard(list_id)
        )
        await callback.answer()
        return

    change = await membership_service.leave(actor=current_user, list_id=list_id)
    change_digests.forget(list_id, current_user)
    try:
        await forget_active_list(state, list_id)
        summaries = await checklist_service.lists_for(current_user)
        await edit_or_send(
            callback,
            f"{left_text(change.checklist)}\n\n{overview_text(summaries)}",
            overview_keyboard(summaries),
        )
        await callback.answer()
    finally:
        # In `finally`: a failed reply must not keep the others from being told.
        await notify(bot, change.notify, left_notice(current_user, change.checklist))
