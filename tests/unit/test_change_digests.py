"""ChangeDigests against a recorded Bot API, with a clock and pauses the tests control."""

import asyncio
import dataclasses
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest
from aiogram import Bot
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import EditMessageText, SendMessage
from sqlalchemy.ext.asyncio import async_sessionmaker

from bot_harness import RecordingSession
from checklist_bot.application.read_models import ListChange
from checklist_bot.domain.entities import Checklist, ListItem, User
from checklist_bot.domain.entities.checklist import MAX_LIST_NAME_LENGTH
from checklist_bot.domain.enums import ListType
from checklist_bot.presentation.telegram.digests import (
    DIGEST_PAUSE,
    EDIT_INTERVAL,
    MAX_ATTEMPTS,
    MAX_DIGEST_LINES,
    MAX_MESSAGE_LENGTH,
    ChangeDigests,
)
from checklist_bot.presentation.telegram.dispatcher import SHUTDOWN_GRACE_SECONDS, create_dispatcher
from checklist_bot.presentation.telegram.texts import added_line, digest_text

START = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
SOME_CALL = SendMessage(chat_id=2, text="")


class World:
    def __init__(self, *, blocked: frozenset[int] = frozenset()) -> None:
        self.now = START
        self.sleeps: list[float] = []
        self.session = RecordingSession(blocked=blocked)
        self.bot = Bot("123456:TEST", session=self.session)
        self.digests = ChangeDigests(clock=lambda: self.now, sleep=self.sleep)
        self.anna, self.boris, self.carol = (
            User.register(telegram_id=n, first_name=name, username=None, now=START)
            for n, name in ((1, "Anna"), (2, "Boris"), (3, "Carol"))
        )
        self.groceries, self.pantry = (
            Checklist.create(
                name=name, list_type=ListType.SHOPPING, owner_id=self.anna.id, now=START
            )
            for name in ("Groceries", "Pantry")
        )

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        await asyncio.sleep(0)

    def report(
        self,
        author: User,
        line: str,
        *,
        checklist: Checklist | None = None,
        to: Sequence[User] | None = None,
    ) -> None:
        change = ListChange(
            checklist=checklist or self.groceries,
            notify=list(to) if to is not None else [self.boris],
        )
        self.digests.report(self.bot, change, author, line)

    async def delivered(self) -> None:
        await self.digests.flush()

    def chat(self, user: User) -> list[str]:
        """What the user's chat shows: each message the bot sent there, edits applied."""
        return [
            text
            for (chat_id, _), text in self.session.messages.items()
            if chat_id == user.telegram_id
        ]

    def calls(self) -> list[str]:
        return [type(call).__name__ for call in self.session.requests]

    def sends_to(self, user: User) -> int:
        return sum(
            isinstance(call, SendMessage) and call.chat_id == user.telegram_id
            for call in self.session.requests
        )


def held_world() -> tuple[World, asyncio.Event]:
    """A world whose pauses last until the event is set: edits wait, first messages do not."""
    release = asyncio.Event()

    async def held(_: float) -> None:
        await release.wait()

    w = World()
    w.digests = ChangeDigests(clock=lambda: w.now, sleep=held)
    return w, release


@pytest.fixture
def w() -> World:
    return World()


async def test_an_authors_changes_grow_one_message(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    assert w.calls() == []  # reporting returns before anything is sent
    await w.delivered()
    w.now += DIGEST_PAUSE - timedelta(seconds=1)
    w.report(w.anna, "➕ added Eggs")
    await w.delivered()

    assert w.chat(w.boris) == [
        "✏️ Anna changed 🛒 <b>Groceries</b>:\n☑ ticked off Milk\n➕ added Eggs\n\n"
        "See the whole list with /lists."
    ]
    assert w.calls() == ["SendMessage", "EditMessageText"]
    assert w.sleeps == [EDIT_INTERVAL]  # edits are spaced out


async def test_a_burst_of_changes_goes_out_in_one_edit(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()

    for title in ("Eggs", "Bread", "Jam"):
        w.report(w.anna, f"☑ ticked off {title}")
    await w.delivered()

    assert w.calls() == ["SendMessage", "EditMessageText"]
    [digest] = w.chat(w.boris)
    assert "Milk\n☑ ticked off Eggs\n☑ ticked off Bread\n☑ ticked off Jam" in digest


async def test_each_author_and_each_list_get_their_own_message(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    w.report(w.carol, "☑ ticked off Bread")
    w.report(w.anna, "➕ added Rice", checklist=w.pantry)
    await w.delivered()
    w.report(w.anna, "☑ ticked off Eggs")
    await w.delivered()

    first, carols, pantry = w.chat(w.boris)
    assert "Milk\n☑ ticked off Eggs" in first
    assert carols.startswith("✏️ Carol changed 🛒 <b>Groceries</b>")
    assert pantry.startswith("✏️ Anna changed 🛒 <b>Pantry</b>")


async def test_a_pause_starts_a_new_message(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()
    w.now += DIGEST_PAUSE + timedelta(seconds=1)
    w.report(w.anna, "☑ ticked off Eggs")
    await w.delivered()

    earlier, later = w.chat(w.boris)
    assert "Eggs" not in earlier
    assert "Milk" not in later


async def test_a_full_message_starts_a_new_one(w: World) -> None:
    for n in range(MAX_DIGEST_LINES + 1):
        w.report(w.anna, f"line {n}")
        await w.delivered()

    full, overflow = w.chat(w.boris)
    assert full.count("\nline ") == MAX_DIGEST_LINES
    assert "\nline 30\n" in overflow


async def test_a_message_that_cannot_be_edited_is_followed_by_what_it_did_not_show(
    w: World,
) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()
    w.session.errors.setdefault(EditMessageText, []).append(
        TelegramBadRequest(method=SOME_CALL, message="Bad Request: message to edit not found")
    )

    w.report(w.anna, "☑ ticked off Eggs")
    w.report(w.anna, "☑ ticked off Rice")
    await w.delivered()

    deleted, replacement = w.chat(w.boris)
    assert "Eggs" not in deleted
    assert "Milk" not in replacement
    assert "☑ ticked off Eggs\n☑ ticked off Rice" in replacement


async def test_a_rate_limited_edit_waits_as_told_and_still_goes_out(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()
    w.session.errors.setdefault(EditMessageText, []).append(
        TelegramRetryAfter(method=SOME_CALL, message="Too Many Requests", retry_after=3)
    )

    w.report(w.anna, "☑ ticked off Eggs")  # and Anna stops here
    await w.delivered()

    [digest] = w.chat(w.boris)
    assert "Milk\n☑ ticked off Eggs" in digest
    assert 3 in w.sleeps


async def test_network_trouble_and_garbled_responses_are_retried(w: World) -> None:
    w.session.errors[SendMessage] = [
        TelegramNetworkError(method=SOME_CALL, message="Request timeout error"),
        ClientDecodeError("Failed to decode object", ValueError("not JSON"), "<html>502</html>"),
    ]

    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()

    [digest] = w.chat(w.boris)
    assert "☑ ticked off Milk" in digest
    assert w.sleeps == [EDIT_INTERVAL, 2 * EDIT_INTERVAL]


async def test_after_repeated_failures_the_lines_wait_for_the_next_change(w: World) -> None:
    w.session.errors[SendMessage] = [
        TelegramNetworkError(method=SOME_CALL, message="Request timeout error")
        for _ in range(MAX_ATTEMPTS)
    ]
    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()
    assert w.chat(w.boris) == []

    w.report(w.anna, "☑ ticked off Eggs")
    await w.delivered()

    [digest] = w.chat(w.boris)
    assert "☑ ticked off Milk\n☑ ticked off Eggs" in digest


async def test_an_edit_that_went_through_unconfirmed_is_not_sent_again(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()
    w.session.errors[EditMessageText] = [
        # The edit reaches Telegram, but its answer comes back garbled...
        ClientDecodeError("Failed to decode object", ValueError("not JSON"), "<html>502</html>"),
        # ...so the retry asks for what the message already shows.
        TelegramBadRequest(method=SOME_CALL, message="Bad Request: message is not modified"),
    ]

    w.report(w.anna, "☑ ticked off Eggs")
    await w.delivered()
    w.report(w.anna, "☑ ticked off Rice")
    await w.delivered()

    assert w.sends_to(w.boris) == 1  # no second message repeating Eggs
    [digest] = w.chat(w.boris)
    assert "Milk\n☑ ticked off Eggs\n☑ ticked off Rice" in digest


async def test_a_rename_that_lengthens_the_header_is_counted_before_a_line_is_added(
    w: World,
) -> None:
    lines = [f"{n} " + "x" * 1300 for n in range(3)]
    for line in lines:
        w.report(w.anna, line)
    await w.delivered()
    renamed = dataclasses.replace(w.groceries)
    renamed.rename("&" * MAX_LIST_NAME_LENGTH, now=START)
    rename_line = "🏷 renamed it from Groceries"
    # Under the old name the line would still fit.
    assert len(digest_text(w.groceries, w.anna, [*lines, rename_line])) <= MAX_MESSAGE_LENGTH

    w.report(w.anna, rename_line, checklist=renamed)
    await w.delivered()

    full, renamed_message = w.chat(w.boris)
    assert all(len(text) <= MAX_MESSAGE_LENGTH for text in (full, renamed_message))
    assert rename_line in renamed_message


async def test_members_who_blocked_the_bot_are_skipped_until_the_author_pauses() -> None:
    w = World(blocked=frozenset({2}))

    w.report(w.anna, "☑ ticked off Milk", to=[w.boris, w.carol])
    await w.delivered()
    w.report(w.anna, "☑ ticked off Eggs", to=[w.boris, w.carol])
    await w.delivered()

    assert w.chat(w.boris) == []
    assert w.sends_to(w.boris) == 1  # not one failing request per change
    [digest] = w.chat(w.carol)
    assert "Milk\n☑ ticked off Eggs" in digest

    w.now += DIGEST_PAUSE + timedelta(seconds=1)
    w.report(w.anna, "☑ ticked off Rice", to=[w.boris, w.carol])
    await w.delivered()

    assert w.sends_to(w.boris) == 2  # after a pause, Boris may have unblocked it


async def test_someone_who_left_a_list_hears_nothing_more_that_was_pending_about_it() -> None:
    w, release = held_world()
    w.report(w.anna, "☑ ticked off Milk", to=[w.boris, w.carol])
    w.report(w.anna, "➕ added Rice", checklist=w.pantry)
    await w.delivered()
    w.report(w.anna, "☑ ticked off Eggs", to=[w.boris, w.carol])  # the edits wait
    w.report(w.anna, "➕ added Jam", checklist=w.pantry)

    w.digests.forget(w.groceries.id, w.boris)
    release.set()
    await w.delivered()

    groceries, pantry = w.chat(w.boris)
    assert "Eggs" not in groceries
    assert "Jam" in pantry
    [carols] = w.chat(w.carol)
    assert "Eggs" in carols

    w.report(w.anna, "☑ ticked off Bread")  # Boris came back: a message of its own
    await w.delivered()

    *_, latest = w.chat(w.boris)
    assert "Bread" in latest
    assert "Milk" not in latest


async def test_a_deleted_list_takes_everything_pending_about_it_along() -> None:
    w, release = held_world()
    w.report(w.anna, "☑ ticked off Milk", to=[w.boris, w.carol])
    w.report(w.carol, "☑ ticked off Rice")
    await w.delivered()
    w.report(w.anna, "☑ ticked off Eggs", to=[w.boris, w.carol])
    w.report(w.carol, "☑ ticked off Jam")

    w.digests.forget(w.groceries.id)
    release.set()
    await w.delivered()

    assert w.calls() == ["SendMessage"] * 3


async def test_no_one_to_tell_sends_nothing(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk", to=[])
    await w.delivered()

    assert w.calls() == []


async def test_at_shutdown_deliveries_get_a_grace_period_and_then_stop() -> None:
    stuck = asyncio.Event()

    async def never_done(_: float) -> None:
        await stuck.wait()

    w = World()
    w.digests = ChangeDigests(clock=lambda: w.now, sleep=never_done)
    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()  # the first message needs no pause
    w.report(w.anna, "☑ ticked off Eggs")  # its edit waits for the pause

    await asyncio.wait_for(w.digests.flush(grace=0.01), timeout=1)

    assert w.calls() == ["SendMessage"]


async def test_stopping_the_bot_gives_pending_digests_their_grace_period() -> None:
    class RecordingDigests(ChangeDigests):
        def __init__(self) -> None:
            super().__init__()
            self.graces: list[float | None] = []

        async def flush(self, grace: float | None = None) -> None:
            self.graces.append(grace)

    digests = RecordingDigests()
    dispatcher = create_dispatcher(session_factory=async_sessionmaker(), change_digests=digests)

    await dispatcher.emit_shutdown()

    assert digests.graces == [SHUTDOWN_GRACE_SECONDS]


def test_one_line_fits_a_message_however_long_and_many_the_titles(w: World) -> None:
    """The first message of a digest has a single line, which must fit on its own."""
    items = [
        ListItem.create(list_id=w.groceries.id, title=f"{n} " + "&" * 190, position=n, now=START)
        for n in range(8)
    ]

    line = added_line(items)

    assert line.count("…") == 5  # five titles shown, each cut short
    assert line.endswith(" and 3 more")
    assert len(digest_text(w.groceries, w.anna, [line])) <= MAX_MESSAGE_LENGTH
