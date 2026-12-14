"""Alembic migration environment (async engine, SQLite batch mode).

The database URL comes from ``sqlalchemy.url`` when it is set on the Alembic config (tests do
this), otherwise from ``DATABASE_URL`` via :class:`DatabaseSettings`, so no bot token is needed.
"""

import asyncio
from logging.config import fileConfig
from typing import Any, Literal

from alembic import context
from alembic.autogenerate.api import AutogenContext
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.types import TypeDecorator

from checklist_bot.config.settings import DatabaseSettings
from checklist_bot.infrastructure.persistence.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _database_url() -> str:
    return config.get_main_option("sqlalchemy.url") or DatabaseSettings().database_url


def _render_item(type_: str, obj: Any, autogen_context: AutogenContext) -> str | Literal[False]:
    """Render custom column types (e.g. ``UtcDateTime``) as their underlying SQLAlchemy type.

    Revisions then never import application code, which may be renamed or removed later.
    Only generic types (``sa.DateTime``, ``sa.String``, ...) are rewritten. A decorator over a
    dialect type (e.g. PostgreSQL ``JSONB``) falls back to Alembic's default rendering, which
    must then be fixed by hand in the revision.
    """
    if (
        type_ == "type"
        and isinstance(obj, TypeDecorator)
        and type(obj.impl).__module__ == "sqlalchemy.sql.sqltypes"
    ):
        return f"sa.{obj.impl!r}"
    return False


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of executing it (``alembic upgrade head --sql``)."""
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        render_item=_render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_migrations(connection: Connection) -> None:
    # SQLite cannot ALTER most table properties; batch mode recreates the table instead.
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
        render_item=_render_item,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    # Deliberately not the application's engine: that one enables SQLite foreign keys, and a
    # batch-mode table rebuild with foreign keys on can cascade-delete rows in child tables.
    engine = create_async_engine(_database_url(), poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
