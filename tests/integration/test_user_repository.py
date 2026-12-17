from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.domain.entities import User
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)

type SessionFactory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
# Larger than a 32-bit integer, as real Telegram IDs can be.
TELEGRAM_ID = 5_000_000_001


def make_user(telegram_id: int = TELEGRAM_ID, created_at: datetime = NOW) -> User:
    return User.register(
        telegram_id=telegram_id, first_name="Anna", username="anna", now=created_at
    )


async def save(session_factory: SessionFactory, user: User) -> None:
    async with session_factory() as session, session.begin():
        await SqlAlchemyUserRepository(session).add(user)


async def load(session_factory: SessionFactory, telegram_id: int) -> User | None:
    async with session_factory() as session:
        return await SqlAlchemyUserRepository(session).get_by_telegram_id(telegram_id)


async def test_added_user_round_trips(session_factory: SessionFactory) -> None:
    user = make_user()

    await save(session_factory, user)

    assert await load(session_factory, TELEGRAM_ID) == user


async def test_unknown_telegram_id_is_not_found(session_factory: SessionFactory) -> None:
    assert await load(session_factory, TELEGRAM_ID) is None


async def test_update_persists_profile_changes(session_factory: SessionFactory) -> None:
    await save(session_factory, make_user())

    async with session_factory() as session, session.begin():
        repository = SqlAlchemyUserRepository(session)
        user = await repository.get_by_telegram_id(TELEGRAM_ID)
        assert user is not None
        user.update_profile(first_name="Anna K", username=None)
        user.seen(NOW + timedelta(hours=3))
        await repository.update(user)

    loaded = await load(session_factory, TELEGRAM_ID)
    assert loaded is not None
    assert (loaded.first_name, loaded.username) == ("Anna K", None)
    assert loaded.last_seen_at == NOW + timedelta(hours=3)


async def test_telegram_id_is_unique(session_factory: SessionFactory) -> None:
    await save(session_factory, make_user())

    with pytest.raises(IntegrityError):
        await save(session_factory, make_user())


async def test_timestamps_are_stored_as_utc(session_factory: SessionFactory) -> None:
    created_in_utc_plus_2 = datetime(2026, 12, 14, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    await save(session_factory, make_user(created_at=created_in_utc_plus_2))

    loaded = await load(session_factory, TELEGRAM_ID)

    assert loaded is not None
    assert loaded.created_at == datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    assert loaded.created_at.tzinfo is UTC


async def test_naive_timestamps_are_rejected(session_factory: SessionFactory) -> None:
    with pytest.raises(StatementError, match="Naive datetime"):
        await save(session_factory, make_user(created_at=datetime(2026, 12, 14, 12, 0)))
