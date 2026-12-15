"""Items: adding by message, ticking, unticking and removing."""

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.domain.entities import User
from checklist_bot.domain.exceptions import ListNotFoundError
from checklist_bot.presentation.telegram.active_list import forget_active_list, get_active_list
from checklist_bot.presentation.telegram.digests import ChangeDigests
from checklist_bot.presentation.telegram.handlers.lists import show_checklist
from checklist_bot.presentation.telegram.keyboards.checklists import (
    RemoveItem,
    SetItemDone,
    checklist_keyboard,
)
from checklist_bot.presentation.telegram.texts import (
    OPEN_A_LIST_FIRST,
    added_line,
    checklist_text,
    completion_line,
    removed_line,
)


def create_router() -> Router:
    """Must be included after every router with message handlers: it takes any plain text."""
    router = Router(name="items")
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    router.callback_query.register(set_item_done, SetItemDone.filter())
    router.callback_query.register(remove_item, RemoveItem.filter())
    router.message.register(add_items, StateFilter(None), F.text, ~F.text.startswith("/"))
    return router


async def add_items(
    message: Message,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
    change_digests: ChangeDigests,
) -> None:
    """Each line of the message becomes an item of the active list."""
    list_id = await get_active_list(state)
    if list_id is None:
        await message.answer(OPEN_A_LIST_FIRST)
        return
    try:
        change, items = await checklist_service.add_items(
            actor=current_user, list_id=list_id, titles=(message.text or "").splitlines()
        )
    except ListNotFoundError:
        await forget_active_list(state, list_id)
        raise
    change_digests.report(bot, change, current_user, added_line(items))
    view = await checklist_service.view(actor=current_user, list_id=list_id)
    # A new message, so the list is shown below the items the user just sent.
    await message.answer(
        checklist_text(view, editing=False),
        reply_markup=checklist_keyboard(view, show_done=False, editing=False),
    )


async def set_item_done(
    callback: CallbackQuery,
    callback_data: SetItemDone,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
    change_digests: ChangeDigests,
) -> None:
    change, item = await checklist_service.set_item_completed(
        actor=current_user, item_id=callback_data.item_id, completed=callback_data.done
    )
    change_digests.report(bot, change, current_user, completion_line(item))
    await show_checklist(
        callback,
        state,
        checklist_service,
        current_user,
        change.checklist.id,
        show_done=callback_data.show_done,
    )
    await callback.answer()


async def remove_item(
    callback: CallbackQuery,
    callback_data: RemoveItem,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
    change_digests: ChangeDigests,
) -> None:
    change, item = await checklist_service.remove_item(
        actor=current_user, item_id=callback_data.item_id
    )
    change_digests.report(bot, change, current_user, removed_line(item))
    list_id = change.checklist.id
    await show_checklist(callback, state, checklist_service, current_user, list_id, editing=True)
    await callback.answer()
