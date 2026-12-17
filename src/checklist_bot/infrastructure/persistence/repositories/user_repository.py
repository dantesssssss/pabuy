"""SQLAlchemy implementation of ``UserRepository``."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from checklist_bot.domain.entities import User
from checklist_bot.infrastructure.persistence.models import UserModel


class SqlAlchemyUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_telegram_id(self, telegram_id: int) -> User | None:
        model = await self._session.scalar(
            select(UserModel).where(UserModel.telegram_id == telegram_id)
        )
        return None if model is None else _to_entity(model)

    async def get_many(self, user_ids: Sequence[UUID]) -> list[User]:
        if not user_ids:
            return []
        models = await self._session.scalars(select(UserModel).where(UserModel.id.in_(user_ids)))
        return [_to_entity(model) for model in models]

    async def add(self, user: User) -> None:
        self._session.add(
            UserModel(
                id=user.id,
                telegram_id=user.telegram_id,
                first_name=user.first_name,
                username=user.username,
                created_at=user.created_at,
                last_seen_at=user.last_seen_at,
            )
        )
        # Flush now so constraint violations surface here rather than at commit.
        await self._session.flush()

    async def update(self, user: User) -> None:
        model = await self._session.get_one(UserModel, user.id)
        model.first_name = user.first_name
        model.username = user.username
        model.last_seen_at = user.last_seen_at
        await self._session.flush()


def _to_entity(model: UserModel) -> User:
    return User(
        id=model.id,
        telegram_id=model.telegram_id,
        first_name=model.first_name,
        username=model.username,
        created_at=model.created_at,
        last_seen_at=model.last_seen_at,
    )
