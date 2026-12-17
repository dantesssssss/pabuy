"""How the bot and the deals job stop: systemd restarts the bot after a crash, but not after a
configuration error, and alerts the admin when the deals job fails."""

import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.methods import GetMe
from sqlalchemy.exc import OperationalError

from checklist_bot import main as entry_point
from checklist_bot.application.interfaces.deals import LeafletRef
from checklist_bot.application.read_models import ModelUsage
from checklist_bot.application.services.deal_service import DealService, MatchReport
from checklist_bot.application.services.leaflet_import_service import ImportReport
from checklist_bot.config import Settings, get_settings
from checklist_bot.domain.entities import DealRun
from checklist_bot.domain.enums import Store
from fakes import (
    FakeChecklistRepository,
    FakeDealRepository,
    FakeItemMatcher,
    FakeItemRepository,
    FakeUnitOfWork,
    FakeUserRepository,
)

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
        entry_point.main([])

    assert stopped.value.code == entry_point.EXIT_CONFIG_ERROR
    assert "BOT_TOKEN: Field required" in capsys.readouterr().err


def test_an_empty_token_stops_the_bot_for_good(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BOT_TOKEN", "")

    with pytest.raises(SystemExit) as stopped:
        entry_point.main([])

    assert stopped.value.code == entry_point.EXIT_CONFIG_ERROR
    assert "BOT_TOKEN: Value error, must look like" in capsys.readouterr().err


def test_a_bad_setting_is_named_but_no_value_is_shown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123456:secret-token")
    monkeypatch.setenv("LOG_LEVEL", "secret-level")

    with pytest.raises(SystemExit) as stopped:
        entry_point.main([])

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
        entry_point.main([])

    assert stopped.value.code == entry_point.EXIT_CONFIG_ERROR


def test_the_systemd_unit_does_not_restart_after_a_configuration_error() -> None:
    unit = UNIT.read_text(encoding="utf-8")

    assert re.search(r"^Restart=on-failure$", unit, re.MULTILINE)
    prevented = re.search(r"^RestartPreventExitStatus=(\d+)$", unit, re.MULTILINE)
    assert prevented
    assert int(prevented.group(1)) == entry_point.EXIT_CONFIG_ERROR


def test_deals_without_a_gemini_key_does_nothing_and_succeeds(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Deal search is optional: the daily timer must not alert on a server without a key."""
    monkeypatch.setenv("BOT_TOKEN", "123456:test-token")
    monkeypatch.setenv("GEMINI_API_KEY", "")

    with caplog.at_level("INFO"), pytest.raises(SystemExit) as stopped:
        entry_point.main(["deals"])

    assert stopped.value.code == 0
    assert "Deal search is off" in caplog.text


@pytest.mark.parametrize(("status", "expected"), [(0, 0), (1, 1)])
def test_the_deals_job_exits_with_the_import_status(
    monkeypatch: pytest.MonkeyPatch, status: int, expected: int
) -> None:
    """A non-zero status is what makes systemd send the failure alert."""

    async def import_once(_: Settings, stores: tuple[Store, ...]) -> int:
        return status

    monkeypatch.setenv("BOT_TOKEN", "123456:test-token")
    monkeypatch.setattr(entry_point, "run_deals", import_once)

    with pytest.raises(SystemExit) as stopped:
        entry_point.main(["deals"])

    assert stopped.value.code == expected


def test_an_unknown_command_is_refused() -> None:
    with pytest.raises(SystemExit) as stopped:
        entry_point.main(["dance"])

    assert stopped.value.code == 2


def test_the_deals_job_can_be_limited_to_some_stores(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[Store, ...]] = []

    async def import_once(_: Settings, stores: tuple[Store, ...]) -> int:
        asked.append(stores)
        return 0

    monkeypatch.setenv("BOT_TOKEN", "123456:test-token")
    monkeypatch.setattr(entry_point, "run_deals", import_once)

    with pytest.raises(SystemExit):
        entry_point.main(["deals", "--store", "hebe", "--store", "lidl"])

    assert asked == [(Store.HEBE, Store.LIDL)]


def test_a_store_without_the_deals_command_is_refused() -> None:
    with pytest.raises(SystemExit) as stopped:
        entry_point.main(["--store", "lidl"])

    assert stopped.value.code == 2


def test_a_deals_run_records_its_counts_failures_and_gemini_use() -> None:
    started = datetime(2026, 12, 17, 11, 0, tzinfo=UTC)
    ref = LeafletRef(
        store=Store.LIDL,
        source_id="1",
        title="Lidl",
        url="https://www.gazetkowo.pl/x",
        valid_from=date(2026, 12, 15),
        valid_until=date(2026, 12, 20),
    )
    report = ImportReport(
        imported=[(ref, 120), (ref, 30)], failures=["HEBE: down"], postponed=["x"], deleted=2
    )
    matching = MatchReport(matched=4, failures=["list 1: bad"], postponed=1, quota_exhausted=True)
    used_up = started + timedelta(minutes=1)
    usage = ModelUsage(day=date(2026, 12, 17), requests={1: 6, 2: 2}, used_up={1: used_up})

    run = entry_point.deal_run(started, report, matching, None, usage)

    assert run.started_at == started
    assert run.finished_at >= started
    assert (run.leaflets_imported, run.offers_imported, run.leaflets_deleted) == (2, 150, 2)
    assert (run.leaflets_postponed, run.lists_matched, run.lists_postponed) == (1, 4, 1)
    assert run.lists_told is None  # before noon
    assert run.quota_exhausted
    assert run.failures == ["HEBE: down", "list 1: bad"]
    assert run.quota_day == date(2026, 12, 17)
    assert run.model_requests == {1: 6, 2: 2}
    assert run.keys_used_up == {1: used_up}


def test_a_deals_run_stopped_at_the_quota_before_matching_asked_gemini_nothing() -> None:
    started = datetime(2026, 12, 17, 7, 0, tzinfo=UTC)  # 16 December in California

    run = entry_point.deal_run(started, ImportReport(quota_exhausted=True), None, [], None)

    assert (run.lists_matched, run.lists_told, run.quota_exhausted) == (0, 0, True)
    assert run.quota_day == date(2026, 12, 16)
    assert run.model_requests == {}


class LockedDealRepository(FakeDealRepository):
    async def add_run(self, run: DealRun) -> None:
        raise OperationalError("INSERT INTO deal_runs", {}, Exception("database is locked"))


async def test_a_run_the_database_cannot_save_only_logs_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The noon run's lists already count as told: their messages must still go out."""
    items = FakeItemRepository()
    checklists = FakeChecklistRepository(items)
    uow = FakeUnitOfWork()
    service = DealService(
        checklists,
        items,
        LockedDealRepository(checklists, items),
        FakeUserRepository(),
        uow,
        matcher=FakeItemMatcher(),
    )
    run = entry_point.deal_run(
        datetime(2026, 12, 17, 11, 0, tzinfo=UTC), ImportReport(), None, [], None
    )

    await entry_point.save_run(service, run)

    assert uow.commits == 0
    assert "Could not save this run for the dashboard: OperationalError" in caplog.text
