"""/settings, and thank-you phrases users suggest for the admin to approve."""

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from checklist_bot.application.services.thanks_service import ThanksService
from checklist_bot.domain.entities import User
from checklist_bot.domain.exceptions import SuggestionsOffError, TooManySuggestionsError
from checklist_bot.presentation.telegram.keyboards.settings import (
    DecidePhrase,
    ReviewPhrases,
    SuggestPhrase,
    next_suggestion_keyboard,
    settings_keyboard,
    suggestion_keyboard,
)
from checklist_bot.presentation.telegram.messaging import edit_or_send, notify
from checklist_bot.presentation.telegram.texts import (
    NO_SUGGESTIONS_WAITING,
    SUGGESTION_CANCELLED,
    decided_text,
    decision_text,
    settings_text,
    suggest_prompt,
    suggested_text,
    suggestion_text,
)


class SuggestForm(StatesGroup):
    text = State()


def create_router() -> Router:
    router = Router(name="settings")
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    # The command first, so it also works while a phrase is awaited. /start, /lists and
    # /newlist are handled by earlier routers, which clear the state.
    router.message.register(settings_command, Command("settings"))
    router.message.register(suggest, SuggestForm.text, F.text, ~F.text.startswith("/"))
    router.message.register(cancel_suggestion, SuggestForm.text, F.text.startswith("/"))
    router.callback_query.register(start_suggesting, SuggestPhrase.filter())
    router.callback_query.register(review, ReviewPhrases.filter())
    router.callback_query.register(decide, DecidePhrase.filter())
    return router


async def settings_command(
    message: Message,
    state: FSMContext,
    current_user: User,
    thanks_service: ThanksService,
    dashboard_url: str | None = None,
) -> None:
    await state.set_state(None)
    view = await thanks_service.settings(current_user)
    await message.answer(settings_text(view), reply_markup=settings_keyboard(view, dashboard_url))


async def start_suggesting(
    callback: CallbackQuery, state: FSMContext, current_user: User, thanks_service: ThanksService
) -> None:
    await thanks_service.start_suggesting(current_user)
    await state.set_state(SuggestForm.text)
    await edit_or_send(callback, suggest_prompt())
    await callback.answer()


async def suggest(
    message: Message,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    thanks_service: ThanksService,
) -> None:
    try:
        # A phrase that breaks the rules, or is there already, raises InvalidPhraseError; the
        # state is kept so the user can send another.
        suggestion = await thanks_service.suggest(actor=current_user, text=message.text or "")
    except (TooManySuggestionsError, SuggestionsOffError):
        await state.set_state(None)
        raise
    await state.set_state(None)
    await message.answer(suggested_text(suggestion))
    if suggestion.notify is not None:
        await notify(
            bot,
            [suggestion.notify],
            suggestion_text(suggestion),
            suggestion_keyboard(suggestion.phrase.id),
        )


async def cancel_suggestion(message: Message, state: FSMContext) -> None:
    """Any other command while a phrase is awaited (e.g. /cancel) suggests nothing."""
    await state.set_state(None)
    await message.answer(SUGGESTION_CANCELLED)


async def review(
    callback: CallbackQuery, current_user: User, thanks_service: ThanksService
) -> None:
    """For the admin: the suggestion waiting longest, with buttons to decide on it."""
    suggestion = await thanks_service.next_suggestion(current_user)
    if suggestion is None:
        await edit_or_send(callback, NO_SUGGESTIONS_WAITING)
    else:
        await edit_or_send(
            callback, suggestion_text(suggestion), suggestion_keyboard(suggestion.phrase.id)
        )
    await callback.answer()


async def decide(
    callback: CallbackQuery,
    callback_data: DecidePhrase,
    bot: Bot,
    current_user: User,
    thanks_service: ThanksService,
) -> None:
    decision = await thanks_service.decide(
        actor=current_user, phrase_id=callback_data.phrase_id, approve=callback_data.approve
    )
    await edit_or_send(
        callback, decision_text(decision), next_suggestion_keyboard(decision.pending)
    )
    await callback.answer("✅ Added" if callback_data.approve else "❌ Rejected")
    await notify(bot, [decision.suggester], decided_text(decision.phrase))
