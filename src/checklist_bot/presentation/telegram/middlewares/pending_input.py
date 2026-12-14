"""Every button abandons a half-finished /newlist or rename."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram.fsm.context import FSMContext
from aiogram.types import TelegramObject


async def abandon_pending_input(
    handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
    event: TelegramObject,
    data: dict[str, Any],
) -> Any:
    """Clear the FSM state before any button's handler runs, whether or not it succeeds, so
    the next text adds items instead of naming a list. Handlers that start asking for a name
    (a list type, 🏷 Rename) set their own state afterwards.

    Registered as an inner ``callback_query`` middleware: it runs only when a handler matched,
    after aiogram's ``FSMContextMiddleware`` has put ``state`` into ``data``.
    """
    state: FSMContext | None = data.get("state")
    if state is not None:
        await state.set_state(None)
    return await handler(event, data)
