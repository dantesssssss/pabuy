import logging
from collections.abc import Iterator

import pytest

from checklist_bot.presentation.web.problems import MAX_MESSAGE, RecentProblems


@pytest.fixture
def problems() -> RecentProblems:
    return RecentProblems(keep=3)


@pytest.fixture
def log(problems: RecentProblems) -> Iterator[logging.Logger]:
    logger = logging.getLogger("test_recent_problems")
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    logger.addHandler(problems)
    yield logger
    logger.removeHandler(problems)


def test_the_last_warnings_and_errors_are_kept_newest_first(
    problems: RecentProblems, log: logging.Logger
) -> None:
    log.info("all fine")
    for n in range(1, 5):
        log.warning("problem %d", n)

    assert [p.message for p in problems.recent()] == ["problem 4", "problem 3", "problem 2"]
    assert {p.level for p in problems.recent()} == {"WARNING"}
    assert problems.recent()[0].logger == "test_recent_problems"


def test_a_long_message_is_cut_and_an_exception_named(
    problems: RecentProblems, log: logging.Logger
) -> None:
    try:
        raise TimeoutError
    except TimeoutError:
        log.exception("x" * 1000)

    [problem] = problems.recent()
    assert len(problem.message) == MAX_MESSAGE
    assert problem.message.endswith("…")
    assert problem.level == "ERROR"


def test_only_the_first_line_is_kept(problems: RecentProblems, log: logging.Logger) -> None:
    # As aiogram logs an exception a handler let through, with its text on the next line.
    log.error("Cause exception while process update id=%d\n%s: %s", 1, "IntegrityError", "Ser")

    assert problems.recent()[0].message == "Cause exception while process update id=1"


def test_the_exception_is_named_after_a_short_message(
    problems: RecentProblems, log: logging.Logger
) -> None:
    try:
        raise TimeoutError
    except TimeoutError:
        log.exception("Polling failed")

    assert problems.recent()[0].message == "Polling failed [TimeoutError]"
