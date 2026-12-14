"""Factory for the aiogram ``Dispatcher``, where routers and middlewares are registered."""

from aiogram import Dispatcher
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def create_dispatcher(*, session_factory: async_sessionmaker[AsyncSession]) -> Dispatcher:
    """Create the dispatcher.

    ``session_factory`` is stored as workflow data, so aiogram passes it by name to every
    middleware and handler that asks for it. Feature routers from ``handlers`` and the
    middlewares from ``middlewares`` are registered here as they are implemented.
    """
    return Dispatcher(session_factory=session_factory)
