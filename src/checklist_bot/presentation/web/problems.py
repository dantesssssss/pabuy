"""The bot's recent warnings and errors, kept in memory for the admin's dashboard."""

import logging
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime

KEEP = 20
# The start of a message tells what went wrong; a traceback stays in the journal.
MAX_MESSAGE = 300


@dataclass(frozen=True, slots=True)
class Problem:
    at: datetime
    level: str
    logger: str
    message: str


class RecentProblems(logging.Handler):
    """Keeps the last ``keep`` records of WARNING and above. Logs never hold tokens or keys
    (CLAUDE.md), so neither does this.

    Only a message's first line, and an exception's type, never its text: aiogram puts an
    unhandled exception's text on a line of its own, and that text may quote what someone
    wrote (a database error's parameters), which the dashboard never shows."""

    def __init__(self, keep: int = KEEP) -> None:
        super().__init__(level=logging.WARNING)
        self._problems: deque[Problem] = deque(maxlen=keep)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # a message whose arguments do not fit, as logging itself allows
            self.handleError(record)
            return
        message = message.split("\n", 1)[0]
        if record.exc_info and record.exc_info[0] is not None:
            message = f"{message} [{record.exc_info[0].__name__}]"
        if len(message) > MAX_MESSAGE:
            message = f"{message[: MAX_MESSAGE - 1]}…"
        self._problems.append(
            Problem(
                at=datetime.fromtimestamp(record.created, UTC),
                level=record.levelname,
                logger=record.name,
                message=message,
            )
        )

    def recent(self) -> list[Problem]:
        """Newest first."""
        return list(reversed(self._problems))
