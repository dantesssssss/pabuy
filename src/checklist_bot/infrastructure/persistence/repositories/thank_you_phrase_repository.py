"""SQLAlchemy implementation of ``ThankYouPhraseRepository``."""

from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from checklist_bot.domain.entities import ThankYouPhrase
from checklist_bot.domain.enums import PhraseStatus
from checklist_bot.infrastructure.persistence.models import ThankYouPhraseModel


class SqlAlchemyThankYouPhraseRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, phrase: ThankYouPhrase) -> bool:
        # ON CONFLICT DO NOTHING: of two people suggesting the same phrase at once, the
        # second is told it is there, rather than failing on the unique key.
        result = await self._session.execute(
            insert(ThankYouPhraseModel)
            .values(
                id=phrase.id,
                text=phrase.text,
                text_key=phrase.text_key,
                status=phrase.status,
                suggested_by=phrase.suggested_by,
                created_at=phrase.created_at,
                decided_at=phrase.decided_at,
            )
            .on_conflict_do_nothing(index_elements=[ThankYouPhraseModel.text_key])
        )
        return cast(CursorResult[Any], result).rowcount == 1

    async def get(self, phrase_id: UUID) -> ThankYouPhrase | None:
        model = await self._session.get(ThankYouPhraseModel, phrase_id)
        return None if model is None else to_phrase(model)

    async def decide(self, phrase: ThankYouPhrase) -> bool:
        result = await self._session.execute(
            update(ThankYouPhraseModel)
            .where(
                ThankYouPhraseModel.id == phrase.id,
                ThankYouPhraseModel.status == PhraseStatus.PENDING,
            )
            .values(status=phrase.status, decided_at=phrase.decided_at)
        )
        return cast(CursorResult[Any], result).rowcount == 1

    async def approved_texts(self) -> list[str]:
        texts = await self._session.scalars(
            select(ThankYouPhraseModel.text)
            .where(ThankYouPhraseModel.status == PhraseStatus.APPROVED)
            .order_by(
                ThankYouPhraseModel.decided_at,
                ThankYouPhraseModel.created_at,
                ThankYouPhraseModel.id,
            )
        )
        return list(texts)

    async def pending_count(self, suggested_by: UUID | None = None) -> int:
        query = select(func.count()).where(ThankYouPhraseModel.status == PhraseStatus.PENDING)
        if suggested_by is not None:
            query = query.where(ThankYouPhraseModel.suggested_by == suggested_by)
        return await self._session.scalar(query) or 0

    async def oldest_pending(self) -> ThankYouPhrase | None:
        model = await self._session.scalar(
            select(ThankYouPhraseModel)
            .where(ThankYouPhraseModel.status == PhraseStatus.PENDING)
            .order_by(ThankYouPhraseModel.created_at, ThankYouPhraseModel.id)
            .limit(1)
        )
        return None if model is None else to_phrase(model)


def to_phrase(model: ThankYouPhraseModel) -> ThankYouPhrase:
    return ThankYouPhrase(
        id=model.id,
        text=model.text,
        text_key=model.text_key,
        status=model.status,
        suggested_by=model.suggested_by,
        created_at=model.created_at,
        decided_at=model.decided_at,
    )
