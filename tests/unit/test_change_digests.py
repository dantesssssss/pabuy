"""ChangeDigests against a recorded Bot API, with a clock and pauses the tests control."""

import asyncio
import dataclasses
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

import pytest
from aiogram import Bot
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import (
    DeleteMessage,
    EditMessageReplyMarkup,
    EditMessageText,
    SendMessage,
    TelegramMethod,
)
from aiogram.methods.base import TelegramType
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import async_sessionmaker

from bot_harness import FakeTime, RecordingSession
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
    THANKS_MEMORY,
    UNDO_WINDOW,
    ChangeDigests,
)
from checklist_bot.presentation.telegram.dispatcher import SHUTDOWN_GRACE_SECONDS, create_dispatcher
from checklist_bot.presentation.telegram.texts import added_line, digest_text

START = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
SOME_CALL = SendMessage(chat_id=2, text="")


class World:
    def __init__(self, *, blocked: frozenset[int] = frozenset()) -> None:
        self.time = FakeTime()
        self.session = RecordingSession(blocked=blocked)
        self.bot = Bot("123456:TEST", session=self.session)
        self.digests = ChangeDigests(clock=self.time.clock, sleep=self.time.sleep)
        self.anna, self.boris, self.carol, self.dave = (
            User.register(telegram_id=n, first_name=name, username=None, now=START)
            for n, name in ((1, "Anna"), (2, "Boris"), (3, "Carol"), (4, "Dave"))
        )
        self.groceries, self.pantry = (
            Checklist.create(
                name=name, list_type=ListType.SHOPPING, owner_id=self.anna.id, now=START
            )
            for name in ("Groceries", "Pantry")
        )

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

    def item(self, title: str) -> ListItem:
        return ListItem.create(list_id=self.groceries.id, title=title, position=0, now=START)

    def set_done(self, author: User, item: ListItem, done: bool) -> None:
        """The author ticks or unticks the item, and Boris is to hear of it."""
        assert item.set_completed(done, by=author.id, at=START)
        change = ListChange(checklist=self.groceries, notify=[self.boris])
        self.digests.report_completion(self.bot, change, author, item)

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


@pytest.fixture
def w() -> World:
    return World()


async def test_an_authors_changes_grow_one_message(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    assert w.calls() == []  # reporting returns before anything is sent
    await w.delivered()
    w.time.now = DIGEST_PAUSE - 1  # Milk was ticked at 0 s
    w.report(w.anna, "➕ added Eggs")
    await w.delivered()

    assert w.chat(w.boris) == [
        "✏️ Anna changed 🛒 <b>Groceries</b>:\n☑ ticked off Milk\n➕ added Eggs\n\n"
        "See the whole list with /lists."
    ]
    assert w.calls() == ["SendMessage", "EditMessageText"]


async def test_each_change_waits_out_its_own_undo_window_and_edits_are_spaced_out(
    w: World,
) -> None:
    w.report(w.anna, "☑ ticked off Milk")  # at 0 s
    w.time.now += 0.5
    w.report(w.anna, "☑ ticked off Eggs")  # at 0.5 s
    await w.delivered()

    # Milk goes out at 2 s, without Eggs, which could still be taken back then. Eggs is past
    # undoing at 2.5 s, but its edit waits until a second after the message was sent.
    assert w.calls() == ["SendMessage", "EditMessageText"]
    assert w.time.sleeps == [UNDO_WINDOW - 0.5, EDIT_INTERVAL]
    [digest] = w.chat(w.boris)
    assert "Milk\n☑ ticked off Eggs" in digest


@pytest.mark.parametrize("ticked_first", [True, False])
async def test_a_tick_set_back_within_the_undo_window_reaches_no_one(
    w: World, ticked_first: bool
) -> None:
    milk = w.item("Milk")
    if not ticked_first:
        milk.set_completed(True, by=w.anna.id, at=START)  # Anna unticks it by mistake
    w.time.stop()
    w.set_done(w.anna, milk, ticked_first)
    await asyncio.sleep(0)  # the delivery starts, and waits out the undo window
    # Carol taps it too, on a list that still shows it as it was: that changes nothing.
    nothing_changed = ListChange(checklist=w.groceries, notify=[])
    w.digests.report_completion(w.bot, nothing_changed, w.carol, milk)
    w.time.now += UNDO_WINDOW - 0.1
    w.set_done(w.anna, milk, not ticked_first)
    w.time.start()
    await w.delivered()

    assert w.calls() == []


async def test_only_the_change_set_back_is_dropped(w: World) -> None:
    milk, bread = w.item("Milk"), w.item("Bread")
    w.report(w.anna, "➕ added Bread")
    w.set_done(w.anna, milk, True)
    w.set_done(w.anna, bread, True)
    w.set_done(w.anna, milk, False)
    w.set_done(w.anna, milk, True)  # meant it after all
    await w.delivered()

    [digest] = w.chat(w.boris)
    assert ":\n➕ added Bread\n☑ ticked off Bread\n☑ ticked off Milk\n\n" in digest


async def test_a_tick_set_back_after_it_went_out_is_taken_out_of_the_message(w: World) -> None:
    milk = w.item("Milk")
    w.report(w.anna, "➕ added Eggs")
    w.set_done(w.anna, milk, True)
    await w.delivered()
    assert buttons(w, w.boris) == ["🙏 Thank you", "✍️ Write to Anna"]

    w.time.now += 60  # a minute later, while the message is still edited
    w.set_done(w.anna, milk, False)
    await w.delivered()

    assert w.chat(w.boris) == [digest_text(w.groceries, w.anna, ["➕ added Eggs"])]
    assert w.calls() == ["SendMessage", "EditMessageText"]
    assert buttons(w, w.boris) == []  # nothing ticked off is left to thank for


@pytest.mark.parametrize("gone_out", [True, False])
async def test_a_message_whose_every_change_was_set_back_is_deleted(
    w: World, gone_out: bool
) -> None:
    milk, bread = w.item("Milk"), w.item("Bread")
    w.set_done(w.anna, milk, True)
    if gone_out:
        await w.delivered()
    else:
        w.time.now += UNDO_WINDOW  # its delivery is late, say Telegram asked to wait
    w.set_done(w.anna, milk, False)
    await w.delivered()

    assert w.chat(w.boris) == []
    assert w.calls() == (["SendMessage", "DeleteMessage"] if gone_out else [])
    if gone_out:
        [deleted] = [call for call in w.session.requests if isinstance(call, DeleteMessage)]
        assert deleted.chat_id == w.boris.telegram_id

    w.set_done(w.anna, bread, True)  # the next change sends a new message
    await w.delivered()
    assert w.chat(w.boris) == [digest_text(w.groceries, w.anna, ["☑ ticked off Bread"])]


@pytest.mark.parametrize("gone_out", [True, False])
async def test_only_the_author_takes_a_tick_back_and_only_before_anyone_else_changes_it(
    w: World, gone_out: bool
) -> None:
    milk = w.item("Milk")
    w.set_done(w.anna, milk, True)
    if gone_out:
        await w.delivered()
    w.set_done(w.carol, milk, False)  # Carol's own change, which takes nothing back
    w.set_done(w.dave, milk, True)
    w.set_done(w.anna, milk, False)  # unticks Dave's tick: a change, not a take-back
    await w.delivered()

    annas, carols, daves = w.chat(w.boris)
    assert "☑ ticked off Milk\n☐ unticked Milk" in annas
    assert "☐ unticked Milk" in carols
    assert "☑ ticked off Milk" in daves


async def test_a_tick_is_taken_back_even_from_a_message_that_just_filled_up(w: World) -> None:
    milk = w.item("Milk")
    for n in range(MAX_DIGEST_LINES - 1):
        w.report(w.anna, f"line {n}")
    w.set_done(w.anna, milk, True)  # the last line that fits
    w.report(w.anna, "➕ added Bread")  # starts a new message
    w.set_done(w.anna, milk, False)
    await w.delivered()

    full, new = w.chat(w.boris)
    assert "Milk" not in full + new
    assert "Bread" in new


async def test_what_failed_deliveries_left_goes_out_even_if_the_next_change_is_taken_back(
    w: World,
) -> None:
    w.session.errors[SendMessage] = [
        TelegramNetworkError(method=SOME_CALL, message="Request timeout error")
        for _ in range(MAX_ATTEMPTS)
    ]
    milk, bread = w.item("Milk"), w.item("Bread")
    w.set_done(w.anna, milk, True)
    w.time.at(4, lambda: w.report(w.anna, "➕ added Eggs"))
    w.time.at(5.5, lambda: w.set_done(w.anna, bread, True))
    await w.delivered()  # tries at 2, 3 and 6 s fail, while Bread is in its undo window
    assert w.chat(w.boris) == []

    w.set_done(w.anna, bread, False)  # Anna's next change only takes Bread back
    await w.delivered()

    [digest] = w.chat(w.boris)
    assert ":\n☑ ticked off Milk\n➕ added Eggs\n\n" in digest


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
    w.time.now += DIGEST_PAUSE + 1
    w.report(w.anna, "☑ ticked off Eggs")
    await w.delivered()

    earlier, later = w.chat(w.boris)
    assert "Eggs" not in earlier
    assert "Milk" not in later


@pytest.mark.parametrize("in_one_burst", [False, True])
async def test_a_full_message_starts_a_new_one(w: World, in_one_burst: bool) -> None:
    for n in range(MAX_DIGEST_LINES + 1):
        w.report(w.anna, f"line {n}")
        if not in_one_burst:
            await w.delivered()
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
    assert 3 in w.time.sleeps


async def test_network_trouble_and_garbled_responses_are_retried(w: World) -> None:
    w.session.errors[SendMessage] = [
        TelegramNetworkError(method=SOME_CALL, message="Request timeout error"),
        ClientDecodeError("Failed to decode object", ValueError("not JSON"), "<html>502</html>"),
    ]

    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()

    [digest] = w.chat(w.boris)
    assert "☑ ticked off Milk" in digest
    assert w.time.sleeps == [UNDO_WINDOW, EDIT_INTERVAL, 2 * EDIT_INTERVAL]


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

    w.time.now += DIGEST_PAUSE + 1
    w.report(w.anna, "☑ ticked off Rice", to=[w.boris, w.carol])
    await w.delivered()

    assert w.sends_to(w.boris) == 2  # after a pause, Boris may have unblocked it


async def test_someone_who_left_a_list_hears_nothing_more_that_was_pending_about_it(
    w: World,
) -> None:
    w.report(w.anna, "☑ ticked off Milk", to=[w.boris, w.carol])
    w.report(w.anna, "➕ added Rice", checklist=w.pantry)
    await w.delivered()
    w.time.stop()
    w.report(w.anna, "☑ ticked off Eggs", to=[w.boris, w.carol])
    w.report(w.anna, "➕ added Jam", checklist=w.pantry)
    await asyncio.sleep(0)  # the deliveries start, and wait out the undo window

    w.digests.forget(w.groceries.id, w.boris)
    w.time.start()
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


async def test_a_deleted_list_takes_everything_pending_about_it_along(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk", to=[w.boris, w.carol])
    w.report(w.carol, "☑ ticked off Rice")
    await w.delivered()
    w.time.stop()
    w.report(w.anna, "☑ ticked off Eggs", to=[w.boris, w.carol])
    w.report(w.carol, "☑ ticked off Jam")
    await asyncio.sleep(0)  # the deliveries start, and wait out the undo window

    w.digests.forget(w.groceries.id)
    w.time.start()
    await w.delivered()

    assert w.calls() == ["SendMessage"] * 3


def buttons(w: World, user: User) -> list[str]:
    """The buttons under the latest message sent or edited in the user's chat."""
    renders = [
        call
        for call in w.session.requests
        if isinstance(call, SendMessage | EditMessageText) and call.chat_id == user.telegram_id
    ]
    markup = renders[-1].reply_markup
    assert markup is None or isinstance(markup, InlineKeyboardMarkup)
    return [] if markup is None else [b.text for row in markup.inline_keyboard for b in row]


async def test_a_message_that_reports_a_tick_can_thank_its_author(w: World) -> None:
    w.report(w.anna, "➕ added Eggs")
    await w.delivered()
    assert buttons(w, w.boris) == []

    w.set_done(w.anna, w.item("Milk"), True)
    await w.delivered()
    assert buttons(w, w.boris) == ["🙏 Thank you", "✍️ Write to Anna"]

    w.report(w.anna, "➕ added Jam")  # later edits keep them
    await w.delivered()
    assert buttons(w, w.boris) == ["🙏 Thank you", "✍️ Write to Anna"]


async def test_unticks_and_ticks_taken_back_have_nothing_to_thank_for(w: World) -> None:
    milk, bread = w.item("Milk"), w.item("Bread")
    assert bread.set_completed(True, by=w.anna.id, at=START)
    w.set_done(w.anna, milk, True)
    w.set_done(w.anna, milk, False)  # the wrong row: taken back at once
    w.set_done(w.anna, bread, False)
    await w.delivered()

    assert w.chat(w.boris) == [digest_text(w.groceries, w.anna, ["☐ unticked Bread"])]
    assert buttons(w, w.boris) == []


async def test_after_a_thank_you_the_message_is_edited_without_the_buttons(w: World) -> None:
    w.set_done(w.anna, w.item("Milk"), True)
    await w.delivered()
    [message_id] = [mid for (chat_id, mid) in w.session.messages if chat_id == w.boris.telegram_id]

    w.digests.thanked(w.boris.telegram_id, w.groceries.id, w.anna.id, message_id + 1)
    w.report(w.anna, "➕ added Eggs")  # thanked from another message: this one keeps them
    await w.delivered()
    assert buttons(w, w.boris) == ["🙏 Thank you", "✍️ Write to Anna"]

    w.digests.thanked(w.boris.telegram_id, w.groceries.id, w.anna.id, message_id)
    w.report(w.anna, "➕ added Jam")
    await w.delivered()
    assert buttons(w, w.boris) == []


def boris_message_ids(w: World) -> list[int]:
    return [mid for (chat_id, mid) in w.session.messages if chat_id == w.boris.telegram_id]


def test_a_member_thanks_once_from_a_message_unless_the_thank_you_did_not_go_out(
    w: World,
) -> None:
    assert w.digests.claim_thanks(2, 10)
    assert not w.digests.claim_thanks(2, 10)  # a double tap, or a replayed button
    assert w.digests.claim_thanks(2, 11)  # another message
    assert w.digests.claim_thanks(3, 10)  # message 10 of another member's chat

    w.digests.release_thanks(2, 10)  # it did not go out
    assert not w.digests.has_thanked(2, 10)
    assert w.digests.claim_thanks(2, 10)
    assert w.digests.has_thanked(2, 10)


async def test_thank_yous_are_forgotten_after_a_while(w: World) -> None:
    assert w.digests.claim_thanks(2, 10)
    await w.time.sleep(THANKS_MEMORY - 1)
    assert not w.digests.claim_thanks(2, 10)
    await w.time.sleep(1)
    assert w.digests.claim_thanks(2, 10)


async def test_a_message_replacing_a_deleted_one_has_buttons_for_its_own_lines(w: World) -> None:
    not_found = TelegramBadRequest(
        method=SOME_CALL, message="Bad Request: message to edit not found"
    )
    w.set_done(w.anna, w.item("Milk"), True)
    await w.delivered()
    [thanked] = boris_message_ids(w)
    w.digests.thanked(w.boris.telegram_id, w.groceries.id, w.anna.id, thanked)

    w.session.errors.setdefault(EditMessageText, []).append(not_found)  # Boris deleted it
    w.set_done(w.anna, w.item("Bread"), True)
    await w.delivered()
    assert w.chat(w.boris)[-1] == digest_text(w.groceries, w.anna, ["☑ ticked off Bread"])
    assert buttons(w, w.boris) == ["🙏 Thank you", "✍️ Write to Anna"]  # not thanked for yet

    w.session.errors.setdefault(EditMessageText, []).append(not_found)  # and that one too
    w.report(w.anna, "➕ added Jam")
    await w.delivered()
    assert w.chat(w.boris)[-1] == digest_text(w.groceries, w.anna, ["➕ added Jam"])
    assert buttons(w, w.boris) == []  # its only line ticks nothing off


class DuringAnEdit(RecordingSession):
    """Runs ``during_edit`` once, while the next edit of a message is on its way: what it
    does reaches Telegram before that edit."""

    def __init__(self) -> None:
        super().__init__()
        self.during_edit: Callable[[], None] | None = None

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,  # noqa: ASYNC109
    ) -> TelegramType:
        if isinstance(method, EditMessageText) and self.during_edit is not None:
            during_edit, self.during_edit = self.during_edit, None
            during_edit()
        return await super().make_request(bot, method, timeout)


async def test_buttons_put_back_by_an_edit_on_its_way_during_a_thank_you_are_taken_away(
    w: World,
) -> None:
    w.session = DuringAnEdit()
    w.bot = Bot("123456:TEST", session=w.session)
    w.set_done(w.anna, w.item("Milk"), True)
    await w.delivered()
    [message_id] = boris_message_ids(w)
    w.session.during_edit = lambda: w.digests.thanked(
        w.boris.telegram_id, w.groceries.id, w.anna.id, message_id
    )

    w.report(w.anna, "➕ added Eggs")  # its edit still carries the buttons
    await w.delivered()

    *_, edit, removal = w.session.requests
    assert isinstance(edit, EditMessageText)
    assert edit.reply_markup is not None
    assert isinstance(removal, EditMessageReplyMarkup)
    assert (removal.chat_id, removal.message_id) == (w.boris.telegram_id, message_id)
    assert removal.reply_markup is None


async def test_no_one_to_tell_sends_nothing(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk", to=[])
    await w.delivered()

    assert w.calls() == []


async def test_at_shutdown_deliveries_get_a_grace_period_and_then_stop(w: World) -> None:
    w.report(w.anna, "☑ ticked off Milk")
    await w.delivered()
    w.time.stop()  # Eggs's undo window lasts longer than the grace period
    w.report(w.anna, "☑ ticked off Eggs")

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


async def test_a_tick_set_back_while_an_edit_shows_it_is_taken_out_by_the_next_edit(
    w: World,
) -> None:
    w.session = DuringAnEdit()
    w.bot = Bot("123456:TEST", session=w.session)
    milk = w.item("Milk")
    w.report(w.anna, "➕ added Eggs")
    await w.delivered()
    w.session.during_edit = lambda: w.set_done(w.anna, milk, False)

    w.set_done(w.anna, milk, True)  # its edit is on its way when Anna unticks it
    await w.delivered()

    assert w.calls() == ["SendMessage", "EditMessageText", "EditMessageText"]
    assert w.chat(w.boris) == [digest_text(w.groceries, w.anna, ["➕ added Eggs"])]


async def test_a_tick_set_back_just_as_its_full_message_was_last_edited_is_taken_out(
    w: World,
) -> None:
    w.session = DuringAnEdit()
    w.bot = Bot("123456:TEST", session=w.session)
    milk = w.item("Milk")
    for n in range(MAX_DIGEST_LINES - 2):
        w.report(w.anna, f"line {n}")
    await w.delivered()

    # Anna unticks Milk right after the last edit of its message, before that delivery is
    # quite over: her tap was already waiting to be handled.
    def untick_next() -> None:
        asyncio.get_running_loop().call_soon(w.set_done, w.anna, milk, False)

    w.session.during_edit = untick_next

    w.set_done(w.anna, milk, True)
    w.report(w.anna, "line 29")  # the message is full
    w.report(w.anna, "➕ added Bread")  # in a new one
    await w.delivered()

    full, new = w.chat(w.boris)
    assert "line 29" in full
    assert "Milk" not in full + new


async def test_a_rename_does_not_make_a_tick_taken_back_overflow_its_message(w: World) -> None:
    milk = w.item("Milk")
    tick = "☑ ticked off Milk"
    filler = "x" * (MAX_MESSAGE_LENGTH - len(digest_text(w.groceries, w.anna, ["", tick])) - 5)
    renamed = dataclasses.replace(w.groceries, name="N" * MAX_LIST_NAME_LENGTH)
    assert len(digest_text(renamed, w.anna, [filler])) > MAX_MESSAGE_LENGTH
    w.report(w.anna, filler)
    w.set_done(w.anna, milk, True)
    await w.delivered()

    assert milk.set_completed(False, by=w.anna.id, at=START)
    change = ListChange(checklist=renamed, notify=[w.boris])  # someone renamed it meanwhile
    w.digests.report_completion(w.bot, change, w.anna, milk)
    await w.delivered()

    [digest] = w.chat(w.boris)
    assert digest == digest_text(w.groceries, w.anna, [filler])  # under the name it had
