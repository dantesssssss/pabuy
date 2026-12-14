"""``/start``: greets the user. Registration itself happens in ``UserMiddleware``."""

from aiogram import F, Router, html
from aiogram.enums import ChatType
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from checklist_bot.domain.entities import User


def create_router() -> Router:
    router = Router(name="start")
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    # Matches "/start" with or without a deep-link payload. The invitation handler
    # (CommandStart(deep_link=True)) must be registered before this router.
    router.message.register(handle_start, CommandStart())
    return router


async def handle_start(message: Message, state: FSMContext, current_user: User) -> None:
    # Abandon any half-finished flow (e.g. naming a new list).
    await state.set_state(None)
    await message.answer(welcome_text(current_user))


def welcome_text(user: User) -> str:
    return (
        f"👋 Hi, <b>{html.quote(user.first_name)}</b>!\n\n"
        "I keep to-do and shopping lists that you tick off with one tap, "
        "and share them with the people you invite.\n\n"
        "/newlist — create a list\n"
        "/lists — your lists"
    )
