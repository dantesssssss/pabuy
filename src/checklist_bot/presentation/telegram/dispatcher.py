"""Factory for the aiogram ``Dispatcher``, where routers and middlewares are registered."""

from aiogram import Dispatcher
from aiogram.fsm.storage.memory import SimpleEventIsolation
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.presentation.telegram.handlers import start
from checklist_bot.presentation.telegram.middlewares.database import DatabaseMiddleware
from checklist_bot.presentation.telegram.middlewares.user import UserMiddleware


def create_dispatcher(*, session_factory: async_sessionmaker[AsyncSession]) -> Dispatcher:
    """Create the dispatcher with its middlewares and routers.

    ``SimpleEventIsolation`` handles updates from the same user in the same chat one at a
    time, so a double tap or a repeated ``/start`` cannot race. Its lock is taken by aiogram's
    built-in middlewares, which run before the ones registered here.
    """
    dispatcher = Dispatcher(events_isolation=SimpleEventIsolation())

    # Update-level middlewares run before event-level ones, so the session exists before the
    # user is registered. Users are registered only from their own messages and button taps:
    # other private-chat updates (e.g. business messages from a connected account's customers)
    # can come from people who never started the bot.
    user_middleware = UserMiddleware()
    dispatcher.update.outer_middleware(DatabaseMiddleware(session_factory))
    dispatcher.message.outer_middleware(user_middleware)
    dispatcher.callback_query.outer_middleware(user_middleware)

    # Routers are built per dispatcher: an aiogram router can only be attached once.
    dispatcher.include_routers(start.create_router())
    return dispatcher
