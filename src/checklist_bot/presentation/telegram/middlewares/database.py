"""Per-update database session and service wiring."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.application.services.membership_service import MembershipService
from checklist_bot.application.services.user_service import UserService
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.invitation_repository import (
    SqlAlchemyInvitationRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from checklist_bot.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork


class DatabaseMiddleware(BaseMiddleware):
    """Gives each update its own session and builds the services on it.

    Services commit their own changes through the unit of work, before the handler talks to
    Telegram. Anything left uncommitted is rolled back when the session closes. Services are
    passed to later middlewares and handlers by name (``user_service``, ...).
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with self._session_factory() as session:
            uow = SqlAlchemyUnitOfWork(session)
            users = SqlAlchemyUserRepository(session)
            data["user_service"] = UserService(users, uow)
            checklists = SqlAlchemyChecklistRepository(session)
            data["checklist_service"] = ChecklistService(
                checklists, SqlAlchemyItemRepository(session), users, uow
            )
            data["membership_service"] = MembershipService(
                checklists, SqlAlchemyInvitationRepository(session), users, uow
            )
            return await handler(event, data)
