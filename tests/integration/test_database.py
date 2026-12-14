from pathlib import Path

from sqlalchemy import text

from checklist_bot.infrastructure.persistence.database import create_database_engine


async def test_sqlite_connections_enforce_foreign_keys(tmp_path: Path) -> None:
    engine = create_database_engine(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
    try:
        async with engine.connect() as connection:
            result = await connection.execute(text("PRAGMA foreign_keys"))
            assert result.scalar_one() == 1
    finally:
        await engine.dispose()
