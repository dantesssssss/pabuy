"""Thanking another member: who may be thanked, which thank-you is shown and sent."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from checklist_bot.application.services.thanks_service import ThanksService
from checklist_bot.domain.entities import Checklist, ListMember, User
from checklist_bot.domain.entities.thanks import MAX_THANKS_MESSAGE_LENGTH
from checklist_bot.domain.enums import ListType
from checklist_bot.domain.exceptions import (
    InvalidThanksMessageError,
    ListNotFoundError,
    MemberNotFoundError,
    ThanksOutOfDateError,
)
from checklist_bot.domain.thank_you_phrases import THANK_YOU_PHRASES
from fakes import FakeChecklistRepository, FakeItemRepository, FakeUserRepository

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


class Harness:
    def __init__(self) -> None:
        self.users = FakeUserRepository()
        self.checklists = FakeChecklistRepository(FakeItemRepository())
        self.picks: list[int] = []  # what ``pick`` returns, in turn
        self.asked: list[int] = []  # how many phrases it was asked to choose from
        self.service = ThanksService(self.checklists, self.users, pick=self._pick)
        self.anna, self.boris, self.carol = (
            self.user(n, name) for n, name in ((1, "Anna"), (2, "Boris"), (3, "Carol"))
        )
        self.groceries = Checklist.create(
            name="Groceries", list_type=ListType.SHOPPING, owner_id=self.anna.id, now=NOW
        )

    def user(self, telegram_id: int, name: str) -> User:
        user = User.register(telegram_id=telegram_id, first_name=name, username=None, now=NOW)
        self.users.users[telegram_id] = user
        return user

    async def share(self, *guests: User) -> None:
        owner = ListMember.owner(list_id=self.groceries.id, user_id=self.anna.id, now=NOW)
        await self.checklists.add(self.groceries, owner)
        for guest in guests:
            await self.checklists.add_member(
                ListMember.editor(list_id=self.groceries.id, user_id=guest.id, now=NOW)
            )

    def _pick(self, n: int) -> int:
        self.asked.append(n)
        return self.picks.pop(0)


@pytest.fixture
async def h() -> Harness:
    harness = Harness()
    await harness.share(harness.boris)
    return harness


async def test_a_thank_you_is_shown_in_a_random_language_then_sent_as_shown(h: Harness) -> None:
    h.picks = [2]

    shown = await h.service.preview(actor=h.boris, list_id=h.groceries.id, telegram_id=1)
    assert shown.index is not None
    sent = await h.service.thank(
        actor=h.boris, list_id=h.groceries.id, telegram_id=1, index=shown.index
    )

    assert h.asked == [len(THANK_YOU_PHRASES)]
    assert (shown.recipient, shown.index, shown.text) == (h.anna, 2, THANK_YOU_PHRASES[2])
    assert (sent.recipient, sent.text, sent.checklist.name) == (h.anna, shown.text, "Groceries")


@pytest.mark.parametrize(("picked", "index"), [(0, 0), (1, 2), (len(THANK_YOU_PHRASES) - 2, -1)])
async def test_another_language_is_never_the_one_shown(h: Harness, picked: int, index: int) -> None:
    h.picks = [picked]

    shown = await h.service.preview(
        actor=h.boris, list_id=h.groceries.id, telegram_id=1, instead_of=1
    )

    assert h.asked == [len(THANK_YOU_PHRASES) - 1]
    assert shown.index == index % len(THANK_YOU_PHRASES)


async def test_a_thank_you_from_before_the_phrases_changed_is_refused(h: Harness) -> None:
    for index in (-1, len(THANK_YOU_PHRASES)):
        with pytest.raises(ThanksOutOfDateError):
            await h.service.thank(actor=h.boris, list_id=h.groceries.id, telegram_id=1, index=index)


async def test_ones_own_message_is_trimmed_and_limited(h: Harness) -> None:
    sent = await h.service.message(
        actor=h.boris, list_id=h.groceries.id, telegram_id=1, text="  You're the best!  "
    )
    assert (sent.text, sent.index) == ("You're the best!", None)

    for text in ("   ", "x" * (MAX_THANKS_MESSAGE_LENGTH + 1)):
        with pytest.raises(InvalidThanksMessageError):
            await h.service.message(actor=h.boris, list_id=h.groceries.id, telegram_id=1, text=text)


async def test_only_another_member_of_the_same_list_can_be_thanked(h: Harness) -> None:
    """The buttons carry IDs a modified client can forge: anyone, or no one."""
    dave = h.user(4, "Dave")
    # Carol uses the bot but is not in this list; no one has ID 99; Boris is Boris.
    for telegram_id in (3, 99, 2):
        with pytest.raises(MemberNotFoundError):
            await h.service.preview(actor=h.boris, list_id=h.groceries.id, telegram_id=telegram_id)
    # Nor may a stranger thank a member, or anyone thank someone in a list that is gone.
    with pytest.raises(ListNotFoundError):
        await h.service.recipient(actor=dave, list_id=h.groceries.id, telegram_id=1)
    with pytest.raises(ListNotFoundError):
        await h.service.recipient(actor=h.boris, list_id=uuid4(), telegram_id=1)


async def test_a_member_who_left_can_no_longer_be_thanked(h: Harness) -> None:
    await h.checklists.remove_member(h.groceries.id, h.anna.id)

    with pytest.raises(MemberNotFoundError):
        await h.service.message(actor=h.boris, list_id=h.groceries.id, telegram_id=1, text="Hi")


def test_every_phrase_is_distinct() -> None:
    """A phrase is told apart only by its position: a duplicate would let 🎲 Another
    language show the same thank-you again."""
    assert len(set(THANK_YOU_PHRASES)) == len(THANK_YOU_PHRASES)
