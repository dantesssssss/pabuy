from aiogram.methods import SendMessage
from aiogram.types import Chat
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot_harness import ANNA, BotHarness
from checklist_bot.domain.entities import User
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)

type SessionFactory = async_sessionmaker[AsyncSession]


async def find_anna(session_factory: SessionFactory) -> User | None:
    async with session_factory() as session:
        return await SqlAlchemyUserRepository(session).get_by_telegram_id(ANNA.id)


async def test_start_in_private_chat_registers_and_greets(
    session_factory: SessionFactory,
) -> None:
    [reply] = await BotHarness(session_factory).send("/start")

    assert isinstance(reply, SendMessage)
    assert reply.chat_id == ANNA.id
    assert "Anna" in reply.text
    assert await find_anna(session_factory) is not None


async def test_registration_survives_a_failed_reply(session_factory: SessionFactory) -> None:
    """Regression: the reply used to share a transaction with the registration."""
    await BotHarness(session_factory, telegram_fails=True).send("/start")

    assert await find_anna(session_factory) is not None


async def test_start_in_group_is_ignored(session_factory: SessionFactory) -> None:
    calls = await BotHarness(session_factory).send("/start", chat=Chat(id=-100, type="group"))

    assert calls == []
    assert await find_anna(session_factory) is None


async def test_business_message_does_not_register_the_sender(
    session_factory: SessionFactory,
) -> None:
    """A connected business account's customers may never have started the bot."""
    await BotHarness(session_factory).send(
        "hello", kind="business_message", business_connection_id="c-1"
    )

    assert await find_anna(session_factory) is None
