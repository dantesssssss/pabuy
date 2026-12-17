"""A run of the daily deals job, as the admin's dashboard shows it, and the AI model's
quota day it counts its requests in."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Self
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

# Google starts each day's free quota at midnight Pacific time (09:00 in Poland).
MODEL_QUOTA_TIMEZONE = ZoneInfo("America/Los_Angeles")
# Kept of a run's failures; the journal has them all.
MAX_RUN_FAILURES = 5
MAX_RUN_FAILURE_LENGTH = 200


def model_quota_day(now: datetime) -> date:
    """The AI model's quota day at ``now``: the Pacific calendar date."""
    return now.astimezone(MODEL_QUOTA_TIMEZONE).date()


@dataclass(slots=True, kw_only=True)
class DealRun:
    """What one run of the deals job did. Counts only, plus the start of its first few
    failures, which name stores, leaflets and lists by ID, never what people wrote."""

    id: UUID
    started_at: datetime
    finished_at: datetime
    leaflets_imported: int
    offers_imported: int
    leaflets_deleted: int
    leaflets_postponed: int  # left for a later run: the model was too busy
    lists_matched: int
    lists_postponed: int
    lists_told: int | None  # None: before noon, when the messages wait (deal_notices_due)
    quota_exhausted: bool
    failure_count: int
    failures: list[str]
    quota_day: date  # the model quota day its requests count in
    model_requests: dict[int, int]  # by API key number, from 1 (never the key itself)
    keys_used_up: dict[int, datetime]  # by key number: when its quota ran out

    @classmethod
    def record(
        cls,
        *,
        started_at: datetime,
        finished_at: datetime,
        leaflets_imported: int,
        offers_imported: int,
        leaflets_deleted: int,
        leaflets_postponed: int,
        lists_matched: int,
        lists_postponed: int,
        lists_told: int | None,
        quota_exhausted: bool,
        failures: Sequence[str],
        quota_day: date,
        model_requests: Mapping[int, int],
        keys_used_up: Mapping[int, datetime],
    ) -> Self:
        """Keeps the first line of the first ``MAX_RUN_FAILURES`` failures, cut short."""
        kept = [_shortened(failure) for failure in failures[:MAX_RUN_FAILURES]]
        return cls(
            id=uuid4(),
            started_at=started_at,
            finished_at=finished_at,
            leaflets_imported=leaflets_imported,
            offers_imported=offers_imported,
            leaflets_deleted=leaflets_deleted,
            leaflets_postponed=leaflets_postponed,
            lists_matched=lists_matched,
            lists_postponed=lists_postponed,
            lists_told=lists_told,
            quota_exhausted=quota_exhausted,
            failure_count=len(failures),
            failures=kept,
            quota_day=quota_day,
            model_requests=dict(model_requests),
            keys_used_up=dict(keys_used_up),
        )


def _shortened(failure: str) -> str:
    line = failure.split("\n", 1)[0]
    if len(line) > MAX_RUN_FAILURE_LENGTH:
        return f"{line[: MAX_RUN_FAILURE_LENGTH - 1]}…"
    return line
