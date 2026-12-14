from pathlib import Path

import pytest
from pydantic import ValidationError

from checklist_bot.config import DatabaseSettings, Environment, Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = PROJECT_ROOT / ".env.example"
SETTINGS_ENV_VARS = ("BOT_TOKEN", "DATABASE_URL", "LOG_LEVEL", "ENVIRONMENT")
FAKE_TOKEN = "123456:test-token"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's shell environment out of these tests."""
    for name in SETTINGS_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_loads_from_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setenv("LOG_LEVEL", "debug")
    monkeypatch.setenv("ENVIRONMENT", "production")

    settings = Settings(_env_file=None)

    assert settings.bot_token.get_secret_value() == FAKE_TOKEN
    assert settings.database_url == "sqlite+aiosqlite:///:memory:"
    assert settings.log_level == "DEBUG"
    assert settings.environment is Environment.PRODUCTION


def test_defaults_apply_when_only_the_token_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)

    settings = Settings(_env_file=None)

    assert settings.database_url.startswith("sqlite+aiosqlite://")
    assert settings.log_level == "INFO"
    assert settings.environment is Environment.DEVELOPMENT


def test_bot_token_is_required() -> None:
    with pytest.raises(ValidationError, match="bot_token"):
        Settings(_env_file=None)


def test_bot_token_is_not_exposed_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)

    settings = Settings(_env_file=None)

    assert FAKE_TOKEN not in repr(settings)
    assert FAKE_TOKEN not in str(settings.model_dump())


def test_unknown_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("LOG_LEVEL", "VERBOSE")

    with pytest.raises(ValidationError, match="log_level"):
        Settings(_env_file=None)


def test_database_settings_do_not_need_a_bot_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Alembic loads DatabaseSettings and must work without BOT_TOKEN."""
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///./other.db")

    assert DatabaseSettings(_env_file=None).database_url == "sqlite+aiosqlite:///./other.db"


def test_env_example_is_loadable() -> None:
    settings = Settings(_env_file=ENV_EXAMPLE)

    assert settings.bot_token.get_secret_value()


def test_env_example_documents_every_setting() -> None:
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    documented = {
        line.split("=", 1)[0].strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert documented == {name.upper() for name in Settings.model_fields}
