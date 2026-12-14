"""Lists: overview, creation, opening, clearing completed items and deletion."""

from uuid import UUID

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.domain.entities import User
from checklist_bot.domain.enums import ListType
from checklist_bot.presentation.telegram.active_list import (
    forget_active_list,
    remember_active_list,
)
from checklist_bot.presentation.telegram.keyboards.checklists import (
    ClearDone,
    DeleteList,
    NewList,
    OpenList,
    ShowLists,
    checklist_keyboard,
    delete_confirmation_keyboard,
    list_type_keyboard,
    overview_keyboard,
)
from checklist_bot.presentation.telegram.messaging import edit_or_send
from checklist_bot.presentation.telegram.texts import (
    ask_name_text,
    checklist_text,
    choose_type_text,
    confirm_delete_text,
    deleted_text,
    overview_text,
)


class NewListForm(StatesGroup):
    name = State()


_NEW_LIST_TYPE = "new_list_type"


def create_router() -> Router:
    router = Router(name="lists")
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    # Commands come first so they also work while the bot is waiting for a list name.
    router.message.register(lists_command, Command("lists"))
    router.message.register(new_list_command, Command("newlist"))
    router.message.register(create_list, NewListForm.name, F.text, ~F.text.startswith("/"))
    router.message.register(cancel_new_list, NewListForm.name, F.text.startswith("/"))

    router.callback_query.register(lists_button, ShowLists.filter())
    router.callback_query.register(new_list_button, NewList.filter())
    router.callback_query.register(open_list, OpenList.filter())
    router.callback_query.register(clear_done, ClearDone.filter())
    router.callback_query.register(delete_list, DeleteList.filter())
    return router


async def show_checklist(
    callback: CallbackQuery,
    state: FSMContext,
    service: ChecklistService,
    actor: User,
    list_id: UUID,
    *,
    show_done: bool = False,
    editing: bool = False,
) -> None:
    """Render a list in place of the callback's message and make it the active list.

    Also abandons a half-finished /newlist, so the next text adds items to this list instead
    of naming a new one.
    """
    view = await service.view(actor=actor, list_id=list_id)
    await state.set_state(None)
    await remember_active_list(state, list_id)
    await edit_or_send(
        callback,
        checklist_text(view, editing=editing, show_done=show_done),
        checklist_keyboard(view, show_done=show_done, editing=editing),
    )


async def lists_command(
    message: Message,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
) -> None:
    await state.set_state(None)
    summaries = await checklist_service.lists_for(current_user)
    await message.answer(overview_text(summaries), reply_markup=overview_keyboard(summaries))


async def lists_button(
    callback: CallbackQuery,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
) -> None:
    await state.set_state(None)
    summaries = await checklist_service.lists_for(current_user)
    await edit_or_send(callback, overview_text(summaries), overview_keyboard(summaries))
    await callback.answer()


async def new_list_command(message: Message, state: FSMContext) -> None:
    await state.set_state(None)
    await message.answer(choose_type_text(), reply_markup=list_type_keyboard())


async def new_list_button(
    callback: CallbackQuery, callback_data: NewList, state: FSMContext
) -> None:
    if callback_data.list_type is None:
        await state.set_state(None)
        await edit_or_send(callback, choose_type_text(), list_type_keyboard())
    else:
        await state.set_state(NewListForm.name)
        await state.update_data({_NEW_LIST_TYPE: callback_data.list_type.value})
        await edit_or_send(callback, ask_name_text(callback_data.list_type))
    await callback.answer()


async def create_list(
    message: Message,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
) -> None:
    list_type = ListType((await state.get_data())[_NEW_LIST_TYPE])
    # An invalid name raises InvalidListNameError; the state is kept so the user can retry.
    checklist = await checklist_service.create_list(
        actor=current_user, name=message.text or "", list_type=list_type
    )
    await state.set_state(None)
    await remember_active_list(state, checklist.id)
    view = await checklist_service.view(actor=current_user, list_id=checklist.id)
    await message.answer(
        checklist_text(view, editing=False),
        reply_markup=checklist_keyboard(view, show_done=False, editing=False),
    )


async def cancel_new_list(message: Message, state: FSMContext) -> None:
    """Any other command while a name is expected (e.g. /cancel) abandons the new list."""
    await state.set_state(None)
    await message.answer("Cancelled. No list was created.")


async def open_list(
    callback: CallbackQuery,
    callback_data: OpenList,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
) -> None:
    await show_checklist(
        callback,
        state,
        checklist_service,
        current_user,
        callback_data.list_id,
        show_done=callback_data.show_done,
        editing=callback_data.editing,
    )
    await callback.answer()


async def clear_done(
    callback: CallbackQuery,
    callback_data: ClearDone,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
) -> None:
    removed = await checklist_service.clear_completed(
        actor=current_user, list_id=callback_data.list_id
    )
    await show_checklist(callback, state, checklist_service, current_user, callback_data.list_id)
    await callback.answer(f"Removed {removed} completed item{'s' if removed != 1 else ''}.")


async def delete_list(
    callback: CallbackQuery,
    callback_data: DeleteList,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
) -> None:
    list_id = callback_data.list_id
    await state.set_state(None)
    if not callback_data.confirmed:
        view = await checklist_service.view(actor=current_user, list_id=list_id)
        await edit_or_send(
            callback, confirm_delete_text(view.checklist), delete_confirmation_keyboard(list_id)
        )
        await callback.answer()
        return

    checklist = await checklist_service.delete_list(actor=current_user, list_id=list_id)
    await forget_active_list(state, list_id)
    summaries = await checklist_service.lists_for(current_user)
    await edit_or_send(
        callback,
        f"{deleted_text(checklist)}\n\n{overview_text(summaries)}",
        overview_keyboard(summaries),
    )
    await callback.answer()
