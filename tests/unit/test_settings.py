from pathlib import Path

import pytest
from pydantic import ValidationError

from checklist_bot.config import DatabaseSettings, Environment, Settings
from checklist_bot.config.settings import DashboardSettings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = PROJECT_ROOT / ".env.example"
SERVER_ENV_EXAMPLE = PROJECT_ROOT / "deploy" / "checklist-bot.env.example"
SERVICE_UNIT = PROJECT_ROOT / "deploy" / "checklist-bot.service"
SETTINGS_ENV_VARS = (
    "BOT_TOKEN",
    "DATABASE_URL",
    "LOG_LEVEL",
    "ENVIRONMENT",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "GEMINI_MIN_INTERVAL_SECONDS",
    "ALERT_CHAT_ID",
    "HEALTH_PORT",
    "DASHBOARD_PORT",
    "DASHBOARD_URL",
)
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


@pytest.mark.parametrize(
    "token", ["", "not-a-token", "abc:secret", "123456:", "123456:with space", " 123456:x"]
)
def test_a_malformed_token_is_rejected_without_showing_it(
    monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    monkeypatch.setenv("BOT_TOKEN", token)

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)

    [problem] = error.value.errors(include_input=False)
    assert problem["loc"] == ("bot_token",)
    assert "@BotFather" in problem["msg"]


def test_bot_token_is_not_exposed_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)

    settings = Settings(_env_file=None)

    assert FAKE_TOKEN not in repr(settings)
    assert FAKE_TOKEN not in str(settings.model_dump())


def test_deal_search_is_off_without_a_gemini_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("GEMINI_API_KEY", "  ")

    assert Settings(_env_file=None).gemini_api_keys == ()


def test_several_gemini_keys_are_kept_in_order_and_not_exposed_in_repr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("GEMINI_API_KEY", " gemini-key-one, gemini-key-two,,gemini-key-one ")

    settings = Settings(_env_file=None)

    assert [key.get_secret_value() for key in settings.gemini_api_keys] == [
        "gemini-key-one",
        "gemini-key-two",
    ]
    assert "gemini-key" not in repr(settings)
    assert "gemini-key" not in str(settings.model_dump())


def test_a_model_name_copied_from_googles_list_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("GEMINI_MODEL", " models/gemini-3.5-flash-lite ")

    assert Settings(_env_file=None).gemini_model == "gemini-3.5-flash-lite"


@pytest.mark.parametrize("model", ["../files", "gemini flash", "Gemini/3", "models/../x"])
def test_a_gemini_model_that_is_not_a_model_name_is_rejected(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    """The name becomes part of the API's URL path."""
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("GEMINI_MODEL", model)

    with pytest.raises(ValidationError, match="gemini_model"):
        Settings(_env_file=None)


@pytest.mark.parametrize(("value", "admin"), [("123456789", 123456789), ("", None), (" ", None)])
def test_the_admin_is_the_person_alerts_go_to(
    monkeypatch: pytest.MonkeyPatch, value: str, admin: int | None
) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("ALERT_CHAT_ID", value)

    assert Settings(_env_file=None).admin_telegram_id == admin


def test_without_alert_chat_id_there_is_no_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)

    assert Settings(_env_file=None).admin_telegram_id is None


@pytest.mark.parametrize("value", ["@anna", "-100123", "0"])
def test_an_admin_that_is_not_a_persons_telegram_id_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("ALERT_CHAT_ID", value)

    with pytest.raises(ValidationError, match="ALERT_CHAT_ID"):
        Settings(_env_file=None)


@pytest.mark.parametrize(("value", "port"), [("8080", 8080), ("", None)])
def test_the_health_page_port_is_optional(
    monkeypatch: pytest.MonkeyPatch, value: str, port: int | None
) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("HEALTH_PORT", value)

    assert Settings(_env_file=None).health_port == port


@pytest.mark.parametrize("value", ["0", "70000", "http"])
def test_a_health_port_that_is_no_port_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("HEALTH_PORT", value)

    with pytest.raises(ValidationError, match="health_port"):
        Settings(_env_file=None)


def test_the_server_has_a_health_page_on_the_port_azure_asks() -> None:
    """The unit sets the port for env files from before the setting; the template agrees."""
    unit = SERVICE_UNIT.read_text(encoding="utf-8").splitlines()

    assert "Environment=HEALTH_PORT=8080" in unit
    assert Settings(_env_file=SERVER_ENV_EXAMPLE).health_port == 8080


def test_the_dashboard_is_on_only_with_its_port_address_and_an_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("DASHBOARD_PORT", "8081")
    monkeypatch.setenv("DASHBOARD_URL", "https://admin.example.com/")
    assert Settings(_env_file=None).dashboard is None  # no admin

    monkeypatch.setenv("ALERT_CHAT_ID", "42")
    assert Settings(_env_file=None).dashboard == DashboardSettings(
        8081, "https://admin.example.com/", 42
    )

    monkeypatch.setenv("DASHBOARD_URL", "")
    assert Settings(_env_file=None).dashboard is None


@pytest.mark.parametrize(
    "value",
    [
        "http://admin.example.com/",
        "admin.example.com",
        "https://",
        "https://user:pw@admin.example.com/",
        "https://admin.example.com/?token=1",
        "https://admin.example.com/#x",
        "https://admin.example.com/a b",
        "https://admin.example.com/dashboard",  # the page is served at the root only
    ],
)
def test_a_dashboard_address_that_is_not_a_plain_https_page_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("DASHBOARD_URL", value)

    with pytest.raises(ValidationError, match="dashboard_url"):
        Settings(_env_file=None)


def test_the_server_serves_the_dashboard_on_the_port_caddy_forwards_to() -> None:
    unit = SERVICE_UNIT.read_text(encoding="utf-8").splitlines()

    assert "Environment=DASHBOARD_PORT=8081" in unit
    assert Settings(_env_file=SERVER_ENV_EXAMPLE).dashboard_port == 8081
    assert Settings(_env_file=SERVER_ENV_EXAMPLE).dashboard_url is None  # server-only


def test_unknown_log_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("LOG_LEVEL", "VERBOSE")

    with pytest.raises(ValidationError, match="log_level"):
        Settings(_env_file=None)


def test_database_settings_do_not_need_a_bot_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Alembic loads DatabaseSettings and must work without BOT_TOKEN."""
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///./other.db")

    assert DatabaseSettings(_env_file=None).database_url == "sqlite+aiosqlite:///./other.db"


@pytest.mark.parametrize("example", [ENV_EXAMPLE, SERVER_ENV_EXAMPLE], ids=lambda p: p.name)
def test_env_example_is_loadable(example: Path) -> None:
    settings = Settings(_env_file=example)

    assert settings.bot_token.get_secret_value()


@pytest.mark.parametrize("example", [ENV_EXAMPLE, SERVER_ENV_EXAMPLE], ids=lambda p: p.name)
def test_env_example_documents_every_setting(example: Path) -> None:
    lines = example.read_text(encoding="utf-8").splitlines()
    documented = {
        line.split("=", 1)[0].strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    }

    variables = {
        str(field.validation_alias or name).upper() for name, field in Settings.model_fields.items()
    }
    assert documented == variables


def test_the_server_keeps_its_database_where_the_service_may_write() -> None:
    """The unit makes the file system read-only except its state directory."""
    settings = Settings(_env_file=SERVER_ENV_EXAMPLE)
    unit = SERVICE_UNIT.read_text(encoding="utf-8").splitlines()

    assert "ProtectSystem=strict" in unit
    assert "StateDirectory=checklist-bot" in unit
    assert settings.database_url.startswith("sqlite+aiosqlite:////var/lib/checklist-bot/")
    assert settings.environment is Environment.PRODUCTION
