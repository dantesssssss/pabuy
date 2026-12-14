from pathlib import Path

from alembic import command
from alembic.config import Config

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_migrations_apply_cleanly_and_match_the_models(tmp_path: Path) -> None:
    """Upgrades an empty database to head, then fails if the ORM models have drifted.

    ``alembic check`` raises when autogenerate would produce a new revision, i.e. when a
    model was changed without a matching migration.
    """
    config = Config(PROJECT_ROOT / "alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{tmp_path / 'migrations.db'}")

    command.upgrade(config, "head")
    command.check(config)
