"""Thanking whoever ticked items off, from the buttons under their change message.

🙏 Thank you shows the thank-you first, as a reply to the change message, so that ✅ Send
can find that message and take its buttons away: one thank-you per message.
"""

import logging
from enum import Enum, auto
from uuid import UUID

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import AiogramError, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, ReplyParameters

from checklist_bot.application.read_models import Thanks
from checklist_bot.application.services.thanks_service import ThanksService
from checklist_bot.domain.entities import User
from checklist_bot.domain.exceptions import (
    ListNotFoundError,
    MemberNotFoundError,
    ThanksOutOfDateError,
)
from checklist_bot.presentation.telegram.digests import ChangeDigests
from checklist_bot.presentation.telegram.keyboards.thanks import (
    NO_PHRASE,
    SendThanks,
    Thank,
    WriteThanks,
    thanks_preview_keyboard,
)
from checklist_bot.presentation.telegram.messaging import describe, edit_or_send
from checklist_bot.presentation.telegram.texts import (
    THANKS_CANCELLED,
    already_thanked_alert,
    already_thanked_text,
    thanks_preview_text,
    thanks_sent_text,
    thanks_text,
    unreachable_alert,
    unreachable_text,
    write_thanks_prompt,
)

logger = logging.getLogger(__name__)

# FSM data while a message of one's own is awaited.
_LIST_ID = "thanks_list_id"
_TELEGRAM_ID = "thanks_telegram_id"
_CHANGE_MESSAGE_ID = "thanks_change_message_id"


class ThanksForm(StatesGroup):
    text = State()


def create_router() -> Router:
    router = Router(name="thanks")
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    # /start, /lists and /newlist are handled by earlier routers, which clear the state.
    router.message.register(send_message, ThanksForm.text, F.text, ~F.text.startswith("/"))
    router.message.register(cancel_message, ThanksForm.text, F.text.startswith("/"))
    router.callback_query.register(show_thanks, Thank.filter())
    router.callback_query.register(send_thanks, SendThanks.filter())
    router.callback_query.register(write_message, WriteThanks.filter())
    return router


async def show_thanks(
    callback: CallbackQuery,
    callback_data: Thank,
    bot: Bot,
    current_user: User,
    thanks_service: ThanksService,
    change_digests: ChangeDigests,
) -> None:
    """🙏 under a change message shows a thank-you to send; 🎲 under that, another one."""
    another = callback_data.instead_of != NO_PHRASE
    thanks = await thanks_service.preview(
        actor=current_user,
        list_id=callback_data.list_id,
        telegram_id=callback_data.telegram_id,
        instead_of=callback_data.instead_of if another else None,
    )
    message = callback.message
    if another:
        change_message_id = _replied_to(message)
    else:
        change_message_id = None if message is None else message.message_id
    if change_message_id is not None and change_digests.has_thanked(
        current_user.telegram_id, change_message_id
    ):
        await callback.answer(already_thanked_alert(thanks.recipient), show_alert=True)
        return
    text = thanks_preview_text(current_user, thanks)
    markup = thanks_preview_keyboard(thanks)
    if another:
        await edit_or_send(callback, text, markup)
    else:
        # A reply, so that ✅ Send knows which change message to take the buttons from.
        await bot.send_message(
            current_user.telegram_id,
            text,
            reply_markup=markup,
            reply_parameters=_reply_to(callback),
        )
    await callback.answer()


async def send_thanks(
    callback: CallbackQuery,
    callback_data: SendThanks,
    bot: Bot,
    current_user: User,
    thanks_service: ThanksService,
    change_digests: ChangeDigests,
) -> None:
    thanks = await thanks_service.thank(
        actor=current_user,
        list_id=callback_data.list_id,
        telegram_id=callback_data.telegram_id,
        index=callback_data.index,
    )
    change_message_id = _replied_to(callback.message)
    if change_message_id is None:
        # Not a reply to a change message (the reply was lost): it could not be told apart
        # from another thank-you for the same changes.
        raise ThanksOutOfDateError
    sent = await _send_once(bot, change_digests, current_user, thanks, change_message_id)
    if sent is not _Sent.SENT:
        alert = already_thanked_alert if sent is _Sent.ALREADY else unreachable_alert
        await callback.answer(alert(thanks.recipient), show_alert=True)
        return
    await edit_or_send(callback, thanks_sent_text(current_user, thanks))
    await _close_change_message(bot, change_digests, current_user, thanks, change_message_id)
    await callback.answer("💛 Sent")


async def write_message(
    callback: CallbackQuery,
    callback_data: WriteThanks,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    thanks_service: ThanksService,
    change_digests: ChangeDigests,
) -> None:
    """✍️ asks for a message of one's own: under the change message, or under a thank-you
    shown, which it replaces."""
    checklist, recipient = await thanks_service.recipient(
        actor=current_user, list_id=callback_data.list_id, telegram_id=callback_data.telegram_id
    )
    message = callback.message
    if callback_data.from_preview:
        change_message_id = _replied_to(message)
    else:
        change_message_id = None if message is None else message.message_id
    if change_message_id is None:
        raise ThanksOutOfDateError
    if change_digests.has_thanked(current_user.telegram_id, change_message_id):
        await callback.answer(already_thanked_alert(recipient), show_alert=True)
        return
    await state.set_state(ThanksForm.text)
    await state.update_data(
        {
            _LIST_ID: str(checklist.id),
            _TELEGRAM_ID: recipient.telegram_id,
            _CHANGE_MESSAGE_ID: change_message_id,
        }
    )
    prompt = write_thanks_prompt(checklist, recipient)
    if callback_data.from_preview:
        await edit_or_send(callback, prompt)
    else:
        await bot.send_message(current_user.telegram_id, prompt)
    await callback.answer()


async def send_message(
    message: Message,
    bot: Bot,
    state: FSMContext,
    current_user: User,
    thanks_service: ThanksService,
    change_digests: ChangeDigests,
) -> None:
    data = await state.get_data()
    try:
        # An empty or overlong message raises InvalidThanksMessageError; the state is kept so
        # the user can send it again.
        thanks = await thanks_service.message(
            actor=current_user,
            list_id=UUID(data[_LIST_ID]),
            telegram_id=int(data[_TELEGRAM_ID]),
            text=message.text or "",
        )
    except (ListNotFoundError, MemberNotFoundError):
        await state.set_state(None)
        raise
    await state.set_state(None)
    change_message_id = int(data[_CHANGE_MESSAGE_ID])
    sent = await _send_once(bot, change_digests, current_user, thanks, change_message_id)
    if sent is not _Sent.SENT:
        reply = already_thanked_text if sent is _Sent.ALREADY else unreachable_text
        await message.answer(reply(thanks.recipient))
        return
    await message.answer(thanks_sent_text(current_user, thanks))
    await _close_change_message(bot, change_digests, current_user, thanks, change_message_id)


async def cancel_message(message: Message, state: FSMContext) -> None:
    """Any other command while a message is awaited (e.g. /cancel) sends nothing."""
    await state.set_state(None)
    await message.answer(THANKS_CANCELLED)


class _Sent(Enum):
    SENT = auto()
    ALREADY = auto()  # a thank-you from that change message went out before
    UNREACHABLE = auto()  # the person thanked blocked the bot


async def _send_once(
    bot: Bot, change_digests: ChangeDigests, sender: User, thanks: Thanks, change_message_id: int
) -> _Sent:
    """Send the thank-you, unless one from that change message went out before."""
    if not change_digests.claim_thanks(sender.telegram_id, change_message_id):
        return _Sent.ALREADY
    try:
        await bot.send_message(thanks.recipient.telegram_id, thanks_text(sender, thanks))
    except TelegramForbiddenError as error:
        change_digests.release_thanks(sender.telegram_id, change_message_id)
        logger.info("Could not thank user %s: %s", thanks.recipient.id, describe(error))
        return _Sent.UNREACHABLE
    except BaseException:
        change_digests.release_thanks(sender.telegram_id, change_message_id)
        raise
    return _Sent.SENT


async def _close_change_message(
    bot: Bot,
    change_digests: ChangeDigests,
    sender: User,
    thanks: Thanks,
    change_message_id: int,
) -> None:
    """Take the thanks buttons away from the change message the thank-you was for. Best
    effort: the thank-you is sent, and a message too old to edit keeps its buttons."""
    change_digests.thanked(
        sender.telegram_id, thanks.checklist.id, thanks.recipient.id, change_message_id
    )
    try:
        await bot.edit_message_reply_markup(
            chat_id=sender.telegram_id, message_id=change_message_id, reply_markup=None
        )
    except AiogramError as error:
        logger.info("Could not remove the thanks buttons: %s", describe(error))


def _reply_to(callback: CallbackQuery) -> ReplyParameters | None:
    if callback.message is None:
        return None
    return ReplyParameters(message_id=callback.message.message_id, allow_sending_without_reply=True)


def _replied_to(message: object) -> int | None:
    """The message a thank-you shown replies to: its change message."""
    if isinstance(message, Message) and message.reply_to_message is not None:
        return message.reply_to_message.message_id
    return None
