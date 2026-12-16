"""Per-update database session and service wiring."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.interfaces.deals import ItemMatcher
from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.application.services.deal_service import DealService, MatchBudget
from checklist_bot.application.services.membership_service import MembershipService
from checklist_bot.application.services.thanks_service import ThanksService
from checklist_bot.application.services.user_service import UserService
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.deal_repository import (
    SqlAlchemyDealRepository,
)
from checklist_bot.infrastructure.persistence.repositories.invitation_repository import (
    SqlAlchemyInvitationRepository,
)
from checklist_bot.infrastructure.persistence.repositories.thank_you_phrase_repository import (
    SqlAlchemyThankYouPhraseRepository,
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

    Without an ``item_matcher`` the server has no deal search: ``deal_service`` is None.
    ``match_budget`` outlives updates, like the middleware, to count each user's matches.
    ``admin_telegram_id`` decides on suggested thank-you phrases.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        item_matcher: ItemMatcher | None = None,
        match_budget: MatchBudget | None = None,
        *,
        admin_telegram_id: int | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._item_matcher = item_matcher
        self._match_budget = match_budget or MatchBudget()
        self._admin_telegram_id = admin_telegram_id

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
            items = SqlAlchemyItemRepository(session)
            deals: SqlAlchemyDealRepository | None = None
            data["deal_service"] = None
            if self._item_matcher is not None:
                deals = SqlAlchemyDealRepository(session)
                data["deal_service"] = DealService(
                    checklists,
                    items,
                    deals,
                    users,
                    uow,
                    matcher=self._item_matcher,
                    budget=self._match_budget,
                )
            data["checklist_service"] = ChecklistService(checklists, items, users, uow, deals=deals)
            data["membership_service"] = MembershipService(
                checklists, SqlAlchemyInvitationRepository(session), users, uow
            )
            data["thanks_service"] = ThanksService(
                checklists,
                users,
                SqlAlchemyThankYouPhraseRepository(session),
                uow,
                admin_telegram_id=self._admin_telegram_id,
            )
            return await handler(event, data)
