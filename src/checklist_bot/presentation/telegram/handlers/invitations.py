"""Invitations: creating a link, and joining a list through one."""

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.deep_linking import create_start_link

from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.application.services.membership_service import MembershipService
from checklist_bot.domain.entities import User
from checklist_bot.presentation.telegram.active_list import remember_active_list
from checklist_bot.presentation.telegram.handlers.lists import show_checklist
from checklist_bot.presentation.telegram.keyboards.checklists import checklist_keyboard
from checklist_bot.presentation.telegram.keyboards.members import (
    AcceptInvitation,
    CreateInvitation,
    DeclineInvitation,
    invitation_keyboard,
)
from checklist_bot.presentation.telegram.messaging import edit_or_send, notify
from checklist_bot.presentation.telegram.texts import (
    DECLINED_TEXT,
    already_member_text,
    checklist_text,
    invitation_text,
    invite_link_text,
    joined_notice,
)


def create_router() -> Router:
    """Must be included before the start router: ``CommandStart()`` there also matches
    ``/start <payload>``."""
    router = Router(name="invitations")
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    router.message.register(open_invitation, CommandStart(deep_link=True))
    router.callback_query.register(create_invitation, CreateInvitation.filter())
    router.callback_query.register(accept_invitation, AcceptInvitation.filter())
    router.callback_query.register(decline_invitation, DeclineInvitation.filter())
    return router


async def create_invitation(
    callback: CallbackQuery,
    callback_data: CreateInvitation,
    bot: Bot,
    current_user: User,
    membership_service: MembershipService,
) -> None:
    checklist, token = await membership_service.create_invitation(
        actor=current_user, list_id=callback_data.list_id
    )
    link = await create_start_link(bot, token)
    # A message of its own, so it can be forwarded as it is.
    await bot.send_message(current_user.telegram_id, invite_link_text(checklist, link))
    await callback.answer()


async def open_invitation(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    current_user: User,
    membership_service: MembershipService,
    checklist_service: ChecklistService,
) -> None:
    """``/start <token>`` from an invitation link: ask before joining, so a link preview or
    an accidental tap cannot use up a single-use invitation."""
    await state.set_state(None)
    token = command.args or ""
    preview = await membership_service.preview_invitation(actor=current_user, token=token)
    if not preview.already_member:
        await message.answer(invitation_text(preview), reply_markup=invitation_keyboard(token))
        return

    view = await checklist_service.view(actor=current_user, list_id=preview.checklist.id)
    await remember_active_list(state, view.checklist.id)
    await message.answer(
        f"{already_member_text(view.checklist)}\n\n{checklist_text(view, editing=False)}",
        reply_markup=checklist_keyboard(view, show_done=False, editing=False),
    )


async def accept_invitation(
    callback: CallbackQuery,
    callback_data: AcceptInvitation,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    membership_service: MembershipService,
    checklist_service: ChecklistService,
) -> None:
    change, joined = await membership_service.accept_invitation(
        actor=current_user, token=callback_data.token
    )
    try:
        await show_checklist(callback, state, checklist_service, current_user, change.checklist.id)
        if joined:
            await callback.answer(f"You joined {change.checklist.name}.")
        else:
            await callback.answer("You are already a member of this list.")
    finally:
        # In `finally`: a failed reply must not keep the others from being told.
        await notify(bot, change.notify, joined_notice(current_user, change.checklist))


async def decline_invitation(callback: CallbackQuery) -> None:
    # Nothing to record: the invitation stays usable until it expires.
    await edit_or_send(callback, DECLINED_TEXT)
    await callback.answer()
