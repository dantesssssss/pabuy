"""Feeds real updates through the production dispatcher, with Telegram replaced by a recorder."""

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import SendMessage, TelegramMethod
from aiogram.methods.base import TelegramType
from aiogram.types import Chat, Message, Update
from aiogram.types import User as TelegramUser
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.domain.entities import User
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from checklist_bot.presentation.telegram.dispatcher import create_dispatcher

type SessionFactory = async_sessionmaker[AsyncSession]

ANNA = TelegramUser(id=42, is_bot=False, first_name="Anna", username="anna")
PRIVATE_CHAT = Chat(id=ANNA.id, type="private")


class TelegramUnavailableError(Exception):
    pass


class RecordingSession(BaseSession):
    """Records Bot API calls instead of sending them. Every call returns None, or raises
    ``TelegramUnavailableError`` when created with ``fail=True``.

    Method signatures (including the ``timeout`` parameters) are fixed by aiogram's BaseSession.
    """

    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self.fail = fail
        self.requests: list[TelegramMethod[Any]] = []

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,  # noqa: ASYNC109
    ) -> TelegramType:
        self.requests.append(method)
        if self.fail:
            raise TelegramUnavailableError
        return cast(TelegramType, None)

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        raise NotImplementedError
        yield b""  # makes this an async generator, like the base method

    async def close(self) -> None:
        pass


def message_from_anna(chat: Chat, text: str, **extra: Any) -> Message:
    return Message(
        message_id=1, date=datetime.now(UTC), chat=chat, from_user=ANNA, text=text, **extra
    )


async def feed(
    session_factory: SessionFactory, update: Update, telegram: RecordingSession | None = None
) -> RecordingSession:
    telegram = telegram or RecordingSession()
    bot = Bot("123456:TEST", session=telegram)
    await create_dispatcher(session_factory=session_factory).feed_update(bot, update)
    return telegram


async def find_anna(session_factory: SessionFactory) -> User | None:
    async with session_factory() as session:
        return await SqlAlchemyUserRepository(session).get_by_telegram_id(ANNA.id)


async def test_start_in_private_chat_registers_and_greets(
    session_factory: SessionFactory,
) -> None:
    update = Update(update_id=1, message=message_from_anna(PRIVATE_CHAT, "/start"))

    telegram = await feed(session_factory, update)

    [reply] = telegram.requests
    assert isinstance(reply, SendMessage)
    assert reply.chat_id == ANNA.id
    assert "Anna" in reply.text
    assert await find_anna(session_factory) is not None


async def test_registration_survives_a_failed_reply(session_factory: SessionFactory) -> None:
    """Regression: the reply used to share a transaction with the registration."""
    update = Update(update_id=1, message=message_from_anna(PRIVATE_CHAT, "/start"))

    with pytest.raises(TelegramUnavailableError):
        await feed(session_factory, update, RecordingSession(fail=True))

    assert await find_anna(session_factory) is not None


async def test_start_in_group_is_ignored(session_factory: SessionFactory) -> None:
    group = Chat(id=-100, type="group")
    update = Update(update_id=1, message=message_from_anna(group, "/start"))

    telegram = await feed(session_factory, update)

    assert telegram.requests == []
    assert await find_anna(session_factory) is None


async def test_business_message_does_not_register_the_sender(
    session_factory: SessionFactory,
) -> None:
    """A connected business account's customers may never have started the bot."""
    message = message_from_anna(PRIVATE_CHAT, "hello", business_connection_id="connection-1")

    await feed(session_factory, Update(update_id=1, business_message=message))

    assert await find_anna(session_factory) is None
