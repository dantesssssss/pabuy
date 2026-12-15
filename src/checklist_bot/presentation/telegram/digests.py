"""Telling the other members of a list what changed, without a message for every tap."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import UUID

from aiogram import Bot
from aiogram.exceptions import (
    AiogramError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)

from checklist_bot.application.read_models import ListChange
from checklist_bot.domain.entities import Checklist, ListItem, User
from checklist_bot.presentation.telegram.messaging import describe
from checklist_bot.presentation.telegram.texts import completion_line, digest_text

logger = logging.getLogger(__name__)

# All times are in seconds.
# A change waits this long before the others hear of it, so that a tick on the wrong row can
# be taken back by unticking it, and they hear of neither.
UNDO_WINDOW = 2.0
# A digest keeps growing while its author keeps changing the list at least this often.
DIGEST_PAUSE = 10 * 60.0
MAX_DIGEST_LINES = 30
MAX_MESSAGE_LENGTH = 4096
# Between two requests about one message: Telegram allows about one a second per chat.
EDIT_INTERVAL = 1.0
# Network trouble or a garbled response: tries before leaving the lines for the next change.
MAX_ATTEMPTS = 3

type Monotonic = Callable[[], float]
type Sleep = Callable[[float], Awaitable[None]]
type _Key = tuple[int, UUID, UUID]  # recipient's Telegram ID, list, author
type _Completion = tuple[UUID, bool]  # an item, and whether it was ticked or unticked


@dataclass(slots=True)
class _Held:
    """A change still in its undo window."""

    line: str
    at: float
    # For a tick or an untick that its author can still take back; None once anyone else has
    # changed the item since.
    completion: _Completion | None


@dataclass(slots=True, kw_only=True)
class _Digest:
    key: _Key
    recipient: User
    author: User
    checklist: Checklist  # as of the latest change, so a rename shows up in the header
    lines: list[str]  # past undoing: in the message, or on their way to it
    held: list[_Held] = field(default_factory=list)  # oldest first
    changed_at: float
    message_id: int | None = None  # None until the message is sent
    shown: int = 0  # how many of ``lines`` the message shows
    tried_at: float | None = None  # when the latest request to send or edit it ended
    delivering: bool = False  # a task is bringing the message up to date
    unreachable: bool = False  # blocked the bot: skipped until the author pauses


class ChangeDigests:
    """One message per member, list and author, edited while the author keeps going.

    The author's first change sends each other member a message, so they get one
    notification. Further changes by the same author to the same list are added to that
    message by editing it, which Telegram does not notify about, until the author pauses for
    ``DIGEST_PAUSE`` or the message is full.

    Each change waits ``UNDO_WINDOW`` before it goes out: ticking an item and unticking it
    again within that time (or the reverse) takes both back, and the others hear of neither.

    ``report`` only records the change; a background task per message delivers it. A slow,
    rate-limited or failing Telegram call therefore never delays or fails the author's
    request, and changes made while a delivery is under way go out with the next edit.

    The digests live in memory, like the FSM storage: after a restart the next change starts
    a new message. One instance per dispatcher (``create_dispatcher``). Times come from the
    monotonic clock, so a correction of the system clock cannot hold notices back.
    """

    def __init__(self, *, clock: Monotonic = time.monotonic, sleep: Sleep = asyncio.sleep) -> None:
        self._clock = clock
        self._sleep = sleep
        self._digests: dict[_Key, _Digest] = {}
        self._tasks: dict[asyncio.Task[None], _Digest] = {}  # deliveries under way

    def report(self, bot: Bot, change: ListChange, author: User, line: str) -> None:
        """Record one committed change for ``change.notify``; delivery happens in the
        background. Call it as soon as the service returns, before replying to the author,
        so that nothing going wrong with the reply can keep the others from hearing of it."""
        self._record(bot, change, author, line, None)

    def report_completion(self, bot: Bot, change: ListChange, author: User, item: ListItem) -> None:
        """Record that the author ticked or unticked ``item``, as ``report`` does. Should
        they set it back within ``UNDO_WINDOW``, the others hear of neither change."""
        completion = (item.id, item.is_completed)
        self._record(bot, change, author, completion_line(item), completion)

    def _record(
        self,
        bot: Bot,
        change: ListChange,
        author: User,
        line: str,
        completion: _Completion | None,
    ) -> None:
        if not change.notify:
            return  # nothing changed, or no one else to tell
        now = self._clock()
        cutoff = now - DIGEST_PAUSE
        self._digests = {
            key: digest
            for key, digest in self._digests.items()
            if digest.changed_at > cutoff or digest.delivering
        }
        if completion is not None:
            self._settle(change.checklist.id, author, completion)
        for user in change.notify:
            key = (user.telegram_id, change.checklist.id, author.id)
            digest = self._digests.get(key)
            if digest is not None and digest.unreachable:
                # Blocked the bot: no failing request per change. Kept until the author pauses,
                # when the pruning above drops it and the next change tries again.
                digest.changed_at = now
                continue
            if (
                digest is not None
                and completion is not None
                and self._take_back(digest, completion, now)
            ):
                digest.checklist, digest.changed_at = change.checklist, now
                self._deliver_soon(bot, digest)
                continue
            if (
                digest is None
                or digest.changed_at <= cutoff
                or not _fits(digest, change.checklist, line)
            ):
                digest = _Digest(
                    key=key,
                    recipient=user,
                    author=author,
                    checklist=change.checklist,
                    lines=[],
                    changed_at=now,
                )
                self._digests[key] = digest
            digest.held.append(_Held(line=line, at=now, completion=completion))
            digest.checklist, digest.changed_at = change.checklist, now
            self._deliver_soon(bot, digest)

    def forget(self, list_id: UUID, recipient: User | None = None) -> None:
        """Drop what has not gone out about a list: to everyone once it is deleted, or to a
        member who left or was removed, whose next message about it then starts afresh."""

        def concerned(key: _Key) -> bool:
            return key[1] == list_id and (recipient is None or key[0] == recipient.telegram_id)

        self._digests = {key: d for key, d in self._digests.items() if not concerned(key)}
        for task, digest in self._tasks.items():
            if concerned(digest.key):
                task.cancel()

    async def flush(self, grace: float | None = None) -> None:
        """Wait for the deliveries under way; after ``grace`` seconds, cancel the rest.

        Called at shutdown with a short grace, and by tests to wait for the messages.
        """
        loop = asyncio.get_running_loop()
        deadline = None if grace is None else loop.time() + grace
        while self._tasks:
            left = None if deadline is None else max(deadline - loop.time(), 0)
            _, pending = await asyncio.wait(set(self._tasks), timeout=left)
            if pending:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                return

    async def _deliver(self, bot: Bot, digest: _Digest) -> None:
        """Bring the member's message up to date with every change, each once its undo
        window has passed, then stop."""
        failures = 0
        try:
            while digest.held or digest.shown < len(digest.lines):
                wait = self._wait(digest)
                if wait > 0:
                    await self._sleep(wait)
                    continue  # a change may have been taken back meanwhile
                now = self._clock()
                while digest.held and digest.held[0].at + UNDO_WINDOW <= now:
                    digest.lines.append(digest.held.pop(0).line)
                lines = list(digest.lines)
                try:
                    await self._request(
                        bot, digest, digest_text(digest.checklist, digest.author, lines)
                    )
                except TelegramRetryAfter as error:
                    await self._sleep(error.retry_after)
                    continue
                except TelegramForbiddenError as error:
                    # Blocked the bot, or never started it: nothing to deliver to.
                    self._give_up(digest, error)
                    return
                except TelegramBadRequest as error:
                    if "message is not modified" not in error.message:
                        if digest.message_id is None:
                            self._give_up(digest, error)
                            return
                        # Deleted, or too old to edit: what it did not show goes into a new one.
                        logger.info(
                            "Replacing a digest for user %s: %s",
                            digest.recipient.id,
                            describe(error),
                        )
                        del digest.lines[: digest.shown]
                        digest.message_id, digest.shown = None, 0
                        continue
                    # Not modified: an earlier try went through after all, its answer lost.
                except AiogramError as error:
                    failures += 1
                    logger.info(
                        "Could not deliver a digest to user %s: %s",
                        digest.recipient.id,
                        describe(error),
                    )
                    if failures >= MAX_ATTEMPTS:
                        return  # the lines wait for the author's next change
                    await self._sleep(EDIT_INTERVAL * failures)
                    continue
                failures = 0
                digest.shown = len(lines)
        finally:
            digest.delivering = False

    def _deliver_soon(self, bot: Bot, digest: _Digest) -> None:
        """Start delivering, unless a delivery is under way or nothing is left to deliver.
        Lines left by a delivery that gave up go out with the author's next change."""
        if digest.delivering or not (digest.held or digest.shown < len(digest.lines)):
            return
        digest.delivering = True
        task = asyncio.create_task(self._deliver(bot, digest))
        self._tasks[task] = digest
        task.add_done_callback(self._finished)

    async def _request(self, bot: Bot, digest: _Digest, text: str) -> None:
        """Send the member's message, or edit it; the next request is spaced from this one's
        end."""
        try:
            if digest.message_id is None:
                message = await bot.send_message(digest.recipient.telegram_id, text)
                digest.message_id = message.message_id
            else:
                await bot.edit_message_text(
                    text, chat_id=digest.recipient.telegram_id, message_id=digest.message_id
                )
        finally:
            digest.tried_at = self._clock()

    def _take_back(self, digest: _Digest, completion: _Completion, now: float) -> bool:
        """Drop the author's tick or untick of the item that this change reverses, if it is
        still in its undo window and no one else has changed the item since. It may be in a
        message the author has just filled, still on its way. Returns whether it did."""
        item_id, completed = completion
        filled = [d for d in self._tasks.values() if d.key == digest.key and d is not digest]
        for candidate in (digest, *reversed(filled)):
            for index in reversed(range(len(candidate.held))):
                held = candidate.held[index]
                if held.completion == (item_id, not completed) and now - held.at < UNDO_WINDOW:
                    del candidate.held[index]
                    return True
        return False

    def _settle(self, list_id: UUID, author: User, completion: _Completion) -> None:
        """What others did to the item before this change can no longer be taken back:
        otherwise Anna's untick after Carol's tick would take back Anna's own earlier tick,
        and the others would last hear that Carol ticked it."""
        for (_, digest_list, digest_author), digest in self._digests.items():
            if digest_list == list_id and digest_author != author.id:
                for held in digest.held:
                    if held.completion is not None and held.completion[0] == completion[0]:
                        held.completion = None

    def _wait(self, digest: _Digest) -> float:
        """Seconds until the message can be brought up to date: until the oldest held change
        is past undoing, and at least ``EDIT_INTERVAL`` after the latest request ended."""
        now = self._clock()
        ready = digest.held[0].at + UNDO_WINDOW if digest.held else now
        if digest.tried_at is not None:
            ready = max(ready, digest.tried_at + EDIT_INTERVAL)
        return ready - now

    def _give_up(self, digest: _Digest, error: AiogramError) -> None:
        logger.info("Could not notify user %s: %s", digest.recipient.id, describe(error))
        digest.unreachable = True

    def _finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.pop(task, None)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Delivering a digest failed", exc_info=error)


def _fits(digest: _Digest, checklist: Checklist, line: str) -> bool:
    """Whether the line fits, under the list's name as of this change (it may be a rename)."""
    lines = [*digest.lines, *(held.line for held in digest.held), line]
    text = digest_text(checklist, digest.author, lines)
    return len(lines) <= MAX_DIGEST_LINES and len(text) <= MAX_MESSAGE_LENGTH
