"""Registers the sender of private-chat messages and button taps as ``current_user``."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import Chat, TelegramObject
from aiogram.types import User as TelegramUser

from checklist_bot.application.services.user_service import UserService


class UserMiddleware(BaseMiddleware):
    """Must run after ``DatabaseMiddleware``, which provides ``user_service``.

    Registered for ``message`` and ``callback_query`` events only (see ``create_dispatcher``).
    Events outside private chats pass through without ``current_user``; the bot's routers
    only handle private chats.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        # Both keys are set by aiogram's built-in UserContextMiddleware.
        sender: TelegramUser | None = data.get("event_from_user")
        chat: Chat | None = data.get("event_chat")
        if sender is not None and chat is not None and chat.type == ChatType.PRIVATE:
            user_service: UserService = data["user_service"]
            data["current_user"] = await user_service.ensure_registered(
                telegram_id=sender.id,
                first_name=sender.first_name,
                username=sender.username,
            )
        return await handler(event, data)
