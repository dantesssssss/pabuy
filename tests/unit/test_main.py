"""How the bot stops: systemd restarts it after a crash, but not after a configuration error."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.methods import GetMe

from checklist_bot import main as entry_point
from checklist_bot.config import Settings, get_settings

UNIT = Path(__file__).resolve().parents[2] / "deploy" / "checklist-bot.service"


@pytest.fixture(autouse=True)
def no_configuration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """No .env (the tests run where there is none) and no settings in the environment."""
    monkeypatch.chdir(tmp_path)
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_a_missing_token_stops_the_bot_for_good(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        entry_point.main()

    assert stopped.value.code == entry_point.EXIT_CONFIG_ERROR
    assert "BOT_TOKEN: Field required" in capsys.readouterr().err


def test_an_empty_token_stops_the_bot_for_good(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BOT_TOKEN", "")

    with pytest.raises(SystemExit) as stopped:
        entry_point.main()

    assert stopped.value.code == entry_point.EXIT_CONFIG_ERROR
    assert "BOT_TOKEN: Value error, must look like" in capsys.readouterr().err


def test_a_bad_setting_is_named_but_no_value_is_shown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123456:secret-token")
    monkeypatch.setenv("LOG_LEVEL", "secret-level")

    with pytest.raises(SystemExit) as stopped:
        entry_point.main()

    assert stopped.value.code == entry_point.EXIT_CONFIG_ERROR
    error = capsys.readouterr().err
    assert "LOG_LEVEL" in error
    assert "secret" not in error.lower()


def test_a_token_telegram_rejects_stops_the_bot_for_good(monkeypatch: pytest.MonkeyPatch) -> None:
    async def rejected(_: Settings) -> None:
        raise TelegramUnauthorizedError(method=GetMe(), message="Unauthorized")

    monkeypatch.setenv("BOT_TOKEN", "123456:revoked-token")
    monkeypatch.setattr(entry_point, "run", rejected)

    with pytest.raises(SystemExit) as stopped:
        entry_point.main()

    assert stopped.value.code == entry_point.EXIT_CONFIG_ERROR


def test_the_systemd_unit_does_not_restart_after_a_configuration_error() -> None:
    unit = UNIT.read_text(encoding="utf-8")

    assert re.search(r"^Restart=on-failure$", unit, re.MULTILINE)
    prevented = re.search(r"^RestartPreventExitStatus=(\d+)$", unit, re.MULTILINE)
    assert prevented
    assert int(prevented.group(1)) == entry_point.EXIT_CONFIG_ERROR
