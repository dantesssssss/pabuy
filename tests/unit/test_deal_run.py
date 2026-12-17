"""What the deals job records of each run, and the AI model's quota day."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from checklist_bot.domain.entities import DealRun
from checklist_bot.domain.entities.deal_run import (
    MAX_RUN_FAILURE_LENGTH,
    MAX_RUN_FAILURES,
    model_quota_day,
)

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def run(**changes: Any) -> DealRun:
    defaults: dict[str, Any] = {
        "started_at": NOW,
        "finished_at": NOW + timedelta(minutes=3),
        "leaflets_imported": 0,
        "offers_imported": 0,
        "leaflets_deleted": 0,
        "leaflets_postponed": 0,
        "lists_matched": 0,
        "lists_postponed": 0,
        "lists_told": None,
        "quota_exhausted": False,
        "failures": [],
        "quota_day": date(2026, 12, 17),
        "model_requests": {},
        "keys_used_up": {},
    }
    return DealRun.record(**(defaults | changes))


def test_a_run_keeps_the_first_line_of_its_first_few_failures_and_counts_them_all() -> None:
    failures = [f"LIDL: failure {n}\nTraceback with details" for n in range(8)]
    failures[0] = "BIEDRONKA " + "x" * 500

    recorded = run(failures=failures)

    assert recorded.failure_count == 8
    assert len(recorded.failures) == MAX_RUN_FAILURES
    assert len(recorded.failures[0]) == MAX_RUN_FAILURE_LENGTH
    assert recorded.failures[0].endswith("…")
    assert recorded.failures[1:] == [f"LIDL: failure {n}" for n in range(1, MAX_RUN_FAILURES)]


def test_a_run_keeps_its_own_copy_of_the_key_counts() -> None:
    requests = {1: 4}

    recorded = run(model_requests=requests)
    requests[1] = 99

    assert recorded.model_requests == {1: 4}


def test_the_quota_day_starts_at_midnight_pacific_time() -> None:
    # Winter: UTC-8. Summer: UTC-7.
    assert model_quota_day(datetime(2026, 12, 17, 7, 59, tzinfo=UTC)) == date(2026, 12, 16)
    assert model_quota_day(datetime(2026, 12, 17, 8, 0, tzinfo=UTC)) == date(2026, 12, 17)
    assert model_quota_day(datetime(2026, 7, 1, 6, 59, tzinfo=UTC)) == date(2026, 6, 30)
    assert model_quota_day(datetime(2026, 7, 1, 7, 0, tzinfo=UTC)) == date(2026, 7, 1)
