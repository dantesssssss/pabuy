from datetime import UTC, datetime
from typing import Any

from aiogram.types import Chat, TelegramObject, Update
from aiogram.types import User as TelegramUser

from checklist_bot.domain.entities import User
from checklist_bot.presentation.telegram.middlewares.user import UserMiddleware

SENDER = TelegramUser(id=42, is_bot=False, first_name="Anna", username="anna")


class RecordingUserService:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def ensure_registered(
        self, *, telegram_id: int, first_name: str, username: str | None
    ) -> User:
        self.calls.append(
            {"telegram_id": telegram_id, "first_name": first_name, "username": username}
        )
        return User.register(
            telegram_id=telegram_id,
            first_name=first_name,
            username=username,
            now=datetime.now(UTC),
        )


async def run_middleware(chat: Chat, service: RecordingUserService) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    async def handler(event: TelegramObject, data: dict[str, Any]) -> None:
        seen.update(data)

    data: dict[str, Any] = {"event_from_user": SENDER, "event_chat": chat, "user_service": service}
    await UserMiddleware()(handler, Update(update_id=1), data)
    return seen


async def test_private_chat_sender_is_registered_and_passed_on() -> None:
    service = RecordingUserService()

    data = await run_middleware(Chat(id=42, type="private"), service)

    assert service.calls == [{"telegram_id": 42, "first_name": "Anna", "username": "anna"}]
    assert data["current_user"].telegram_id == 42


async def test_group_chat_sender_is_not_registered() -> None:
    service = RecordingUserService()

    data = await run_middleware(Chat(id=-100, type="group"), service)

    assert service.calls == []
    assert "current_user" not in data
