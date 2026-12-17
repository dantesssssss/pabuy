from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.domain.entities import ThankYouPhrase, User
from checklist_bot.infrastructure.persistence.repositories.thank_you_phrase_repository import (
    SqlAlchemyThankYouPhraseRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)

type SessionFactory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


async def two_users(session: AsyncSession) -> tuple[User, User]:
    users = SqlAlchemyUserRepository(session)
    anna = User.register(telegram_id=1, first_name="Anna", username=None, now=NOW)
    boris = User.register(telegram_id=2, first_name="Boris", username=None, now=NOW)
    await users.add(anna)
    await users.add(boris)
    return anna, boris


async def test_a_phrase_is_saved_once_whatever_came_of_it(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        anna, boris = await two_users(session)
        phrases = SqlAlchemyThankYouPhraseRepository(session)
        merci = ThankYouPhrase.suggest(text="Merci !", by=anna.id, now=NOW)
        assert await phrases.add(merci)
        merci.reject(NOW + timedelta(hours=1))
        assert await phrases.decide(merci)

        again = ThankYouPhrase.suggest(text="MERCI", by=boris.id, now=NOW)
        assert not await phrases.add(again)  # the same, and rejected: not saved again

    async with session_factory() as session:
        phrases = SqlAlchemyThankYouPhraseRepository(session)
        assert await phrases.get(merci.id) == merci
        assert await phrases.get(again.id) is None


async def test_approved_phrases_come_in_approval_order_and_pending_ones_are_counted(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        anna, boris = await two_users(session)
        phrases = SqlAlchemyThankYouPhraseRepository(session)
        suggested = [
            ThankYouPhrase.suggest(text=text, by=by.id, now=NOW + timedelta(minutes=n))
            for n, (text, by) in enumerate(
                [("Gracias", anna), ("Merci", boris), ("Grazie", boris), ("Obrigado", anna)]
            )
        ]
        for phrase in suggested:
            assert await phrases.add(phrase)
        gracias, merci, grazie, _ = suggested
        merci.approve(NOW + timedelta(hours=1))
        gracias.approve(NOW + timedelta(hours=2))
        for phrase in (merci, gracias):
            assert await phrases.decide(phrase)

    async with session_factory() as session:
        phrases = SqlAlchemyThankYouPhraseRepository(session)
        assert await phrases.approved_texts() == ["Merci", "Gracias"]
        assert await phrases.pending_count() == 2
        assert await phrases.pending_count(boris.id) == 1
        assert await phrases.oldest_pending() == grazie


async def test_a_phrase_is_decided_exactly_when_it_is_not_pending(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session:
        anna, _ = await two_users(session)
        phrase = ThankYouPhrase.suggest(text="Danke", by=anna.id, now=NOW)
        broken = replace(phrase, decided_at=NOW)
        with pytest.raises(IntegrityError):
            await SqlAlchemyThankYouPhraseRepository(session).add(broken)


async def test_of_two_decisions_at_once_only_the_first_is_saved(
    session_factory: SessionFactory,
) -> None:
    """A double tap: both read the phrase while it was pending."""
    async with session_factory() as session, session.begin():
        anna, _ = await two_users(session)
        merci = ThankYouPhrase.suggest(text="Merci", by=anna.id, now=NOW)
        await SqlAlchemyThankYouPhraseRepository(session).add(merci)
    approved, rejected = replace(merci), replace(merci)
    approved.approve(NOW + timedelta(minutes=1))
    rejected.reject(NOW + timedelta(minutes=2))

    async with session_factory() as session, session.begin():
        phrases = SqlAlchemyThankYouPhraseRepository(session)
        assert await phrases.decide(approved)
        assert not await phrases.decide(rejected)

    async with session_factory() as session:
        assert await SqlAlchemyThankYouPhraseRepository(session).get(merci.id) == approved
