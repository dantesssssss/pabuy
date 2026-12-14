from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.infrastructure.persistence.database import (
    create_database_engine,
    create_session_factory,
)
from checklist_bot.infrastructure.persistence.models import Base


@pytest.fixture
async def session_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A session factory for a fresh SQLite file with the current schema.

    The schema comes from the models; test_migrations.py checks that the migrations agree.
    """
    engine = create_database_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield create_session_factory(engine)
    await engine.dispose()
