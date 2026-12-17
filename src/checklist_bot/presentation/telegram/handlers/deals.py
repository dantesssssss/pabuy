"""Deal search: choosing a shopping list's stores, its Deals screen, and which items
new-deal messages name."""

from aiogram import Bot, F, Router, html
from aiogram.enums import ChatType
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.application.services.deal_service import DealService
from checklist_bot.domain.entities import User
from checklist_bot.domain.exceptions import DealSearchUnavailableError, DomainError
from checklist_bot.presentation.telegram.digests import ChangeDigests
from checklist_bot.presentation.telegram.handlers.errors import GENERIC_ERROR
from checklist_bot.presentation.telegram.handlers.lists import show_checklist
from checklist_bot.presentation.telegram.keyboards.checklists import DealStores, ShowDeals
from checklist_bot.presentation.telegram.keyboards.deals import (
    SetDealMessages,
    SetDealStore,
    ShowDealMessages,
    TurnOffDeals,
    back_keyboard,
    deal_messages_keyboard,
    deals_keyboard,
    stores_keyboard,
)
from checklist_bot.presentation.telegram.messaging import edit_or_send
from checklist_bot.presentation.telegram.texts import (
    LOOKING_FOR_DEALS,
    deal_messages_line,
    deal_messages_text,
    deal_stores_line,
    deals_text,
    looking_for_deals_text,
    stores_text,
)


def create_router() -> Router:
    router = Router(name="deals")
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    router.callback_query.register(show_stores, DealStores.filter())
    router.callback_query.register(set_store, SetDealStore.filter())
    router.callback_query.register(turn_off, TurnOffDeals.filter())
    router.callback_query.register(show_deals, ShowDeals.filter())
    router.callback_query.register(show_deal_messages, ShowDealMessages.filter())
    router.callback_query.register(set_deal_messages, SetDealMessages.filter())
    return router


def _available(deal_service: DealService | None) -> DealService:
    """None when the server has no Gemini key: a button from before it was removed."""
    if deal_service is None:
        raise DealSearchUnavailableError
    return deal_service


async def show_stores(
    callback: CallbackQuery,
    callback_data: DealStores,
    current_user: User,
    deal_service: DealService | None = None,
) -> None:
    service = _available(deal_service)
    checklist = await service.deal_list(actor=current_user, list_id=callback_data.list_id)
    await edit_or_send(callback, stores_text(checklist), stores_keyboard(checklist))
    await callback.answer()


async def set_store(
    callback: CallbackQuery,
    callback_data: SetDealStore,
    bot: Bot,
    current_user: User,
    change_digests: ChangeDigests,
    deal_service: DealService | None = None,
) -> None:
    service = _available(deal_service)
    change = await service.set_store(
        actor=current_user,
        list_id=callback_data.list_id,
        store=callback_data.store,
        watch=callback_data.watch,
    )
    change_digests.report(bot, change, current_user, deal_stores_line(change.checklist.deal_stores))
    await edit_or_send(callback, stores_text(change.checklist), stores_keyboard(change.checklist))
    await callback.answer()


async def turn_off(
    callback: CallbackQuery,
    callback_data: TurnOffDeals,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    checklist_service: ChecklistService,
    change_digests: ChangeDigests,
    deal_service: DealService | None = None,
) -> None:
    service = _available(deal_service)
    change = await service.turn_off(actor=current_user, list_id=callback_data.list_id)
    change_digests.report(bot, change, current_user, deal_stores_line(change.checklist.deal_stores))
    await show_checklist(callback, state, checklist_service, current_user, change.checklist.id)
    await callback.answer("Deal search is off.")


async def show_deals(
    callback: CallbackQuery,
    callback_data: ShowDeals,
    current_user: User,
    deal_service: DealService | None = None,
) -> None:
    service = _available(deal_service)
    list_id = callback_data.list_id
    if not await service.needs_matching(actor=current_user, list_id=list_id):
        view = await service.deals(actor=current_user, list_id=list_id)
        await edit_or_send(callback, deals_text(view), deals_keyboard(view.checklist))
        await callback.answer()
        return

    # Asking the AI model takes seconds: answer the tap now, before Telegram gives up on it,
    # and say what is going on.
    await callback.answer(LOOKING_FOR_DEALS)
    await edit_or_send(callback, looking_for_deals_text(), back_keyboard(list_id))
    try:
        view = await service.deals(actor=current_user, list_id=list_id)
    except Exception as error:
        # The tap is answered, so the errors router can no longer show an alert: replace
        # "Looking for deals…" with what went wrong. The service left nothing uncommitted.
        # (The model failing is no error: the Deals screen says so itself.)
        text = str(error) if isinstance(error, DomainError) else GENERIC_ERROR
        await edit_or_send(callback, html.quote(text), back_keyboard(list_id))
        if isinstance(error, DomainError):
            return
        raise
    await edit_or_send(callback, deals_text(view), deals_keyboard(view.checklist))


async def show_deal_messages(
    callback: CallbackQuery,
    callback_data: ShowDealMessages,
    current_user: User,
    deal_service: DealService | None = None,
) -> None:
    service = _available(deal_service)
    view = await service.deal_messages(actor=current_user, list_id=callback_data.list_id)
    await edit_or_send(callback, deal_messages_text(view), deal_messages_keyboard(view))
    await callback.answer()


async def set_deal_messages(
    callback: CallbackQuery,
    callback_data: SetDealMessages,
    bot: Bot,
    current_user: User,
    change_digests: ChangeDigests,
    deal_service: DealService | None = None,
) -> None:
    service = _available(deal_service)
    change, view, item = await service.set_deal_messages(
        actor=current_user, item_id=callback_data.item_id, on=callback_data.on
    )
    change_digests.report(
        bot, change, current_user, deal_messages_line(item.title, on=callback_data.on)
    )
    await edit_or_send(callback, deal_messages_text(view), deal_messages_keyboard(view))
    await callback.answer()
