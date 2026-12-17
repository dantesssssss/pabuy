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
from checklist_bot.presentation.telegram.keyboards.thanks import thanks_keyboard
from checklist_bot.presentation.telegram.messaging import describe
from checklist_bot.presentation.telegram.texts import completion_line, digest_text

logger = logging.getLogger(__name__)

# All times are in seconds.
# A change waits this long before the others hear of it, so that a tick on the wrong row can
# be taken back by unticking it, and they hear of neither. Taken back later, it is taken out
# of the message again.
UNDO_WINDOW = 2.0
# A digest keeps growing while its author keeps changing the list at least this often.
DIGEST_PAUSE = 10 * 60.0
MAX_DIGEST_LINES = 30
MAX_MESSAGE_LENGTH = 4096
# Between two requests about one message: Telegram allows about one a second per chat.
EDIT_INTERVAL = 1.0
# Network trouble or a garbled response: tries before leaving the lines for the next change.
MAX_ATTEMPTS = 3
# How long a member's thank-you from a change message is remembered, so that the message
# cannot send another; by then its buttons are long gone.
THANKS_MEMORY = 7 * 24 * 60 * 60.0

type Monotonic = Callable[[], float]
type Sleep = Callable[[float], Awaitable[None]]
type _Key = tuple[int, UUID, UUID]  # recipient's Telegram ID, list, author
type _Completion = tuple[UUID, bool]  # an item, and whether it was ticked or unticked


@dataclass(slots=True, eq=False)
class _Line:
    """One change, as a line of the message. Compared by identity: two changes may read the
    same."""

    text: str
    at: float  # when it was made
    # For a tick or an untick that its author can take back, by setting the item back; None
    # once anyone else has changed the item since.
    completion: _Completion | None
    tick: bool  # an item ticked off: while the message shows it, the member can thank


@dataclass(slots=True, kw_only=True)
class _Digest:
    key: _Key
    recipient: User
    author: User
    checklist: Checklist  # as of the latest change, so a rename shows up in the header
    lines: list[_Line]  # past the undo window: in the message, or on their way to it
    held: list[_Line] = field(default_factory=list)  # still in the undo window, oldest first
    changed_at: float
    message_id: int | None = None  # None until the message is sent
    shown: list[_Line] = field(default_factory=list)  # the lines the message shows
    tried_at: float | None = None  # when the latest request to send or edit it ended
    delivering: bool = False  # a task is bringing the message up to date
    unreachable: bool = False  # blocked the bot: skipped until the author pauses
    thanked: bool = False  # the member thanked the author for it: the buttons are gone


class ChangeDigests:
    """One message per member, list and author, edited while the author keeps going.

    The author's first change sends each other member a message, so they get one
    notification. Further changes by the same author to the same list are added to that
    message by editing it, which Telegram does not notify about, until the author pauses for
    ``DIGEST_PAUSE`` or the message is full.

    Each change waits ``UNDO_WINDOW`` before it goes out: ticking an item and unticking it
    again within that time (or the reverse) takes both back, and the others hear of neither.
    Unticking it later, while the message is still edited, takes the tick out of the message,
    which is deleted if that leaves nothing in it.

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
        # When each change message was thanked from, by (member's Telegram ID, message ID).
        self._thanks: dict[tuple[int, int], float] = {}

    def report(self, bot: Bot, change: ListChange, author: User, line: str) -> None:
        """Record one committed change for ``change.notify``; delivery happens in the
        background. Call it as soon as the service returns, before replying to the author,
        so that nothing going wrong with the reply can keep the others from hearing of it."""
        self._record(bot, change, author, line, None, tick=False)

    def report_completion(self, bot: Bot, change: ListChange, author: User, item: ListItem) -> None:
        """Record that the author ticked or unticked ``item``, as ``report`` does. Should
        they set it back, the others hear of neither change (``_take_back``)."""
        completion = (item.id, item.is_completed)
        self._record(bot, change, author, completion_line(item), completion, tick=item.is_completed)

    def _record(
        self,
        bot: Bot,
        change: ListChange,
        author: User,
        line: str,
        completion: _Completion | None,
        *,
        tick: bool,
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
                and digest.changed_at > cutoff
                and (changed := self._take_back(digest, completion)) is not None
            ):
                digest.changed_at = now
                # A rename shows up in the header only if the message still fits under it.
                if _fits(changed, change.checklist):
                    changed.checklist = change.checklist
                # It may be a message the author filled, whose delivery just ended.
                self._deliver_soon(bot, changed)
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
            digest.held.append(_Line(text=line, at=now, completion=completion, tick=tick))
            digest.checklist, digest.changed_at = change.checklist, now
            self._deliver_soon(bot, digest)

    def claim_thanks(self, member_telegram_id: int, message_id: int) -> bool:
        """Whether the member may thank from this change message: not if they already did.
        One thank-you per message whatever the client sends, such as a double tap, several
        thank-yous shown, or a replayed button. Claims it: ``release_thanks`` gives it back
        should the thank-you not go out. Kept in memory for ``THANKS_MEMORY``."""
        now = self._clock()
        self._thanks = {key: at for key, at in self._thanks.items() if at > now - THANKS_MEMORY}
        key = (member_telegram_id, message_id)
        if key in self._thanks:
            return False
        self._thanks[key] = now
        return True

    def release_thanks(self, member_telegram_id: int, message_id: int) -> None:
        self._thanks.pop((member_telegram_id, message_id), None)

    def has_thanked(self, member_telegram_id: int, message_id: int) -> bool:
        """Whether the member thanked from this change message: so as not to ask them for a
        message of their own that could not be sent."""
        return (member_telegram_id, message_id) in self._thanks

    def thanked(
        self, recipient_telegram_id: int, list_id: UUID, author_id: UUID, message_id: int
    ) -> None:
        """The member thanked the author from the message ``message_id``: if it is a
        message this instance still edits, its later edits go without the buttons. Removing
        them from the message now is the caller's part."""
        key = (recipient_telegram_id, list_id, author_id)
        for digest in (*self._digests.values(), *self._tasks.values()):
            if digest.key == key and digest.message_id == message_id:
                digest.thanked = True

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
            while _behind(digest):
                wait = self._wait(digest)
                if wait > 0:
                    await self._sleep(wait)
                    continue  # a change may have been taken back meanwhile
                now = self._clock()
                while digest.held and digest.held[0].at + UNDO_WINDOW <= now:
                    digest.lines.append(digest.held.pop(0))
                lines = list(digest.lines)
                try:
                    if lines:
                        await self._request(bot, digest, lines)
                    elif digest.message_id is not None:
                        await self._withdraw(bot, digest, digest.message_id)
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
                        digest.lines = [line for line in digest.lines if line not in digest.shown]
                        # A new message: thanks for the old one do not carry over.
                        digest.message_id, digest.shown, digest.thanked = None, [], False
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
                digest.shown = lines
        finally:
            digest.delivering = False

    def _deliver_soon(self, bot: Bot, digest: _Digest) -> None:
        """Start delivering, unless a delivery is under way or nothing is left to deliver.
        Lines left by a delivery that gave up go out with the author's next change."""
        if digest.delivering or not _behind(digest):
            return
        digest.delivering = True
        task = asyncio.create_task(self._deliver(bot, digest))
        self._tasks[task] = digest
        task.add_done_callback(self._finished)

    async def _request(self, bot: Bot, digest: _Digest, lines: list[_Line]) -> None:
        """Send the member's message, or edit it, to show ``lines``; the next request is
        spaced from this one's end. An edit without the thanks buttons removes them."""
        text = digest_text(digest.checklist, digest.author, [line.text for line in lines])
        markup = (
            thanks_keyboard(digest.checklist.id, digest.author)
            if any(line.tick for line in lines) and not digest.thanked
            else None
        )
        try:
            if digest.message_id is None:
                message = await bot.send_message(
                    digest.recipient.telegram_id, text, reply_markup=markup
                )
                digest.message_id = message.message_id
            else:
                await bot.edit_message_text(
                    text,
                    chat_id=digest.recipient.telegram_id,
                    message_id=digest.message_id,
                    reply_markup=markup,
                )
                if markup is not None and digest.thanked:
                    await self._drop_buttons(bot, digest, digest.message_id)
        finally:
            digest.tried_at = self._clock()

    async def _withdraw(self, bot: Bot, digest: _Digest, message_id: int) -> None:
        """Every change the message told of was taken back: delete it, as there is nothing
        left to tell. The author's next change sends a new one."""
        try:
            await bot.delete_message(digest.recipient.telegram_id, message_id)
            digest.message_id, digest.thanked = None, False
        finally:
            digest.tried_at = self._clock()

    async def _drop_buttons(self, bot: Bot, digest: _Digest, message_id: int) -> None:
        """The member thanked the author while an edit with the buttons was on its way:
        landing after their removal, it may have put them back. Best effort."""
        try:
            await bot.edit_message_reply_markup(
                chat_id=digest.recipient.telegram_id, message_id=message_id, reply_markup=None
            )
        except AiogramError as error:
            logger.info("Could not remove the thanks buttons: %s", describe(error))

    def _take_back(self, digest: _Digest, completion: _Completion) -> _Digest | None:
        """Drop the author's latest tick or untick of the item, if this change reverses it
        and no one else has changed the item since: within its undo window it never goes
        out, and after that its line is taken out of the message, which is edited (or
        deleted, if nothing is left). It may be in a message the author has just filled,
        still on its way. Returns the digest it changed, to bring up to date, or None."""
        item_id, completed = completion
        filled = [d for d in self._tasks.values() if d.key == digest.key and d is not digest]
        for candidate in (digest, *reversed(filled)):
            for lines in (candidate.held, candidate.lines):  # the newest first
                for index in reversed(range(len(lines))):
                    earlier = lines[index].completion
                    if earlier is not None and earlier[0] == item_id:
                        if earlier[1] == completed:
                            return None  # the same again: not a reversal
                        del lines[index]
                        return candidate
        return None

    def _settle(self, list_id: UUID, author: User, completion: _Completion) -> None:
        """What others did to the item before this change can no longer be taken back:
        otherwise Anna's untick after Carol's tick would take back Anna's own earlier tick,
        and the others would last hear that Carol ticked it."""
        for digest in (*self._digests.values(), *self._tasks.values()):
            _, digest_list, digest_author = digest.key
            if digest_list == list_id and digest_author != author.id:
                for line in (*digest.held, *digest.lines):
                    if line.completion is not None and line.completion[0] == completion[0]:
                        line.completion = None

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


def _behind(digest: _Digest) -> bool:
    """Whether the message is not up to date: changes to show, or lines to take out."""
    return bool(digest.held) or digest.lines != digest.shown


def _fits(digest: _Digest, checklist: Checklist, line: str | None = None) -> bool:
    """Whether the message fits, with the new line if any, under the list's name as of this
    change (it may be a rename)."""
    lines = [old.text for old in (*digest.lines, *digest.held)]
    if line is not None:
        lines.append(line)
    text = digest_text(checklist, digest.author, lines)
    return len(lines) <= MAX_DIGEST_LINES and len(text) <= MAX_MESSAGE_LENGTH
