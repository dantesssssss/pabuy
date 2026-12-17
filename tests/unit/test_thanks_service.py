"""Thanking another member: who may be thanked, which thank-you is shown and sent; and
thank-you phrases users suggest for the admin to approve."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from checklist_bot.application.read_models import SettingsView
from checklist_bot.application.services.thanks_service import ThanksService
from checklist_bot.domain.entities import Checklist, ListMember, ThankYouPhrase, User
from checklist_bot.domain.entities.thank_you_phrase import MAX_PENDING_SUGGESTIONS, phrase_key
from checklist_bot.domain.entities.thanks import MAX_THANKS_MESSAGE_LENGTH
from checklist_bot.domain.enums import ListType, PhraseStatus
from checklist_bot.domain.exceptions import (
    InvalidPhraseError,
    InvalidThanksMessageError,
    ListNotFoundError,
    MemberNotFoundError,
    PhraseAlreadyDecidedError,
    PhraseNotFoundError,
    SuggestionsOffError,
    ThanksOutOfDateError,
    TooManySuggestionsError,
)
from checklist_bot.domain.thank_you_phrases import APPROVED_PHRASES_FROM, THANK_YOU_PHRASES
from fakes import (
    FakeChecklistRepository,
    FakeItemRepository,
    FakeThankYouPhraseRepository,
    FakeUnitOfWork,
    FakeUserRepository,
)

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


ADMIN_ID = 9
FILE = len(THANK_YOU_PHRASES)


class Harness:
    def __init__(self, *, admin_telegram_id: int | None = ADMIN_ID) -> None:
        self.users = FakeUserRepository()
        self.checklists = FakeChecklistRepository(FakeItemRepository())
        self.phrases = FakeThankYouPhraseRepository()
        self.uow = FakeUnitOfWork()
        self.now = NOW
        self.picks: list[int] = []  # what ``pick`` returns, in turn
        self.asked: list[int] = []  # how many phrases it was asked to choose from
        self.service = ThanksService(
            self.checklists,
            self.users,
            self.phrases,
            self.uow,
            admin_telegram_id=admin_telegram_id,
            clock=lambda: self.now,
            pick=self._pick,
        )
        self.anna, self.boris, self.carol, self.admin = (
            self.user(n, name)
            for n, name in ((1, "Anna"), (2, "Boris"), (3, "Carol"), (ADMIN_ID, "Admin"))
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


def test_every_phrase_is_distinct_and_numbered_below_the_approved_ones() -> None:
    """A phrase is told apart only by its number: a duplicate would let 🎲 Another language
    show the same thank-you again, and a suggestion is refused if it matches one."""
    assert len({phrase_key(phrase) for phrase in THANK_YOU_PHRASES}) == FILE
    assert FILE < APPROVED_PHRASES_FROM


# --- Suggested phrases ---


async def test_a_suggestion_waits_for_the_admin_then_may_be_picked(h: Harness) -> None:
    suggestion = await h.service.suggest(actor=h.boris, text=" Merci  beaucoup ! ")
    assert (suggestion.phrase.text, suggestion.phrase.status) == (
        "Merci beaucoup !",
        PhraseStatus.PENDING,
    )
    assert (suggestion.suggester, suggestion.notify, h.uow.commits) == (h.boris, h.admin, 1)
    h.picks = [0]
    await h.service.preview(actor=h.boris, list_id=h.groceries.id, telegram_id=1)
    assert h.asked == [FILE]  # not picked while it waits

    waiting = await h.service.next_suggestion(h.admin)
    assert waiting is not None
    assert (waiting.phrase.id, waiting.suggester) == (suggestion.phrase.id, h.boris)
    decision = await h.service.decide(actor=h.admin, phrase_id=waiting.phrase.id, approve=True)
    assert (decision.phrase.status, decision.suggester, decision.pending) == (
        PhraseStatus.APPROVED,
        h.boris,
        0,
    )
    assert await h.service.next_suggestion(h.admin) is None

    h.picks = [FILE]
    shown = await h.service.preview(actor=h.boris, list_id=h.groceries.id, telegram_id=1)
    assert h.asked[-1] == FILE + 1
    assert (shown.index, shown.text) == (APPROVED_PHRASES_FROM, "Merci beaucoup !")
    sent = await h.service.thank(
        actor=h.boris, list_id=h.groceries.id, telegram_id=1, index=APPROVED_PHRASES_FROM
    )
    assert sent.text == "Merci beaucoup !"


async def test_approved_phrases_are_numbered_in_the_order_they_were_approved(h: Harness) -> None:
    first = await h.service.suggest(actor=h.boris, text="Gracias amigo")
    second = await h.service.suggest(actor=h.boris, text="Merci beaucoup")
    await h.service.decide(actor=h.admin, phrase_id=second.phrase.id, approve=True)
    h.now += timedelta(hours=1)
    await h.service.decide(actor=h.admin, phrase_id=first.phrase.id, approve=True)

    h.picks = [FILE]  # another one than the first approved: the next one
    shown = await h.service.preview(
        actor=h.boris, list_id=h.groceries.id, telegram_id=1, instead_of=APPROVED_PHRASES_FROM
    )

    assert h.asked == [FILE + 1]
    assert (shown.index, shown.text) == (APPROVED_PHRASES_FROM + 1, "Gracias amigo")
    for index in (FILE, APPROVED_PHRASES_FROM - 1, APPROVED_PHRASES_FROM + 2):
        with pytest.raises(ThanksOutOfDateError):
            await h.service.thank(actor=h.boris, list_id=h.groceries.id, telegram_id=1, index=index)


async def test_a_rejected_suggestion_is_not_picked_and_cannot_be_suggested_again(
    h: Harness,
) -> None:
    suggestion = await h.service.suggest(actor=h.boris, text="Ta muchly")
    decision = await h.service.decide(actor=h.admin, phrase_id=suggestion.phrase.id, approve=False)
    assert decision.phrase.status is PhraseStatus.REJECTED

    with pytest.raises(InvalidPhraseError, match="already there"):
        await h.service.suggest(actor=h.carol, text="TA MUCHLY!")
    h.picks = [0]
    await h.service.preview(actor=h.boris, list_id=h.groceries.id, telegram_id=1)
    assert h.asked == [FILE]


@pytest.mark.parametrize("text", ["thank you", "DZIEKUJE", "Merci 🙏"])
async def test_a_phrase_from_the_file_cannot_be_suggested(h: Harness, text: str) -> None:
    with pytest.raises(InvalidPhraseError, match="already there"):
        await h.service.suggest(actor=h.boris, text=text)
    assert h.uow.commits == 0


async def test_a_user_may_have_a_few_suggestions_waiting(h: Harness) -> None:
    for n in range(MAX_PENDING_SUGGESTIONS):
        await h.service.suggest(actor=h.boris, text=f"Thanks a lot {'!' * n} number {n}")
    with pytest.raises(TooManySuggestionsError):
        await h.service.start_suggesting(h.boris)
    with pytest.raises(TooManySuggestionsError):
        await h.service.suggest(actor=h.boris, text="One more")
    await h.service.start_suggesting(h.carol)  # others still may

    waiting = await h.service.next_suggestion(h.admin)
    assert waiting is not None
    await h.service.decide(actor=h.admin, phrase_id=waiting.phrase.id, approve=False)
    await h.service.suggest(actor=h.boris, text="One more")


async def test_the_admins_own_suggestions_are_added_at_once(h: Harness) -> None:
    for n in range(MAX_PENDING_SUGGESTIONS + 1):
        suggestion = await h.service.suggest(actor=h.admin, text=f"Cheers number {n}")
        assert suggestion.phrase.status is PhraseStatus.APPROVED
        assert suggestion.notify is None

    assert await h.service.next_suggestion(h.admin) is None
    h.picks = [0]
    await h.service.preview(actor=h.boris, list_id=h.groceries.id, telegram_id=1)
    assert h.asked == [FILE + MAX_PENDING_SUGGESTIONS + 1]


async def test_only_the_admin_reviews_and_decides(h: Harness) -> None:
    """The buttons carry a suggestion's ID, which anyone can send."""
    suggestion = await h.service.suggest(actor=h.boris, text="Gracias amigo")
    with pytest.raises(PhraseNotFoundError):
        await h.service.next_suggestion(h.boris)
    for actor in (h.boris, h.anna):
        with pytest.raises(PhraseNotFoundError):
            await h.service.decide(actor=actor, phrase_id=suggestion.phrase.id, approve=True)
    with pytest.raises(PhraseNotFoundError):
        await h.service.decide(actor=h.admin, phrase_id=uuid4(), approve=True)

    await h.service.decide(actor=h.admin, phrase_id=suggestion.phrase.id, approve=True)
    with pytest.raises(PhraseAlreadyDecidedError, match="already added"):
        await h.service.decide(actor=h.admin, phrase_id=suggestion.phrase.id, approve=False)
    assert (await h.service.settings(h.boris)).pending is None


class ReadsBeforeDeciding(FakeThankYouPhraseRepository):
    """Reads a phrase as it was suggested: as if someone decided it after this read."""

    def __init__(self) -> None:
        super().__init__()
        self.suggested: dict[UUID, ThankYouPhrase] = {}

    async def add(self, phrase: ThankYouPhrase) -> bool:
        self.suggested[phrase.id] = replace(phrase)
        return await super().add(phrase)

    async def get(self, phrase_id: UUID) -> ThankYouPhrase | None:
        phrase = self.suggested.get(phrase_id)
        return None if phrase is None else replace(phrase)


async def test_a_suggestion_decided_meanwhile_keeps_the_first_decision(h: Harness) -> None:
    """A double tap, or Telegram and the dashboard at once: both read it while pending."""
    phrases = ReadsBeforeDeciding()
    service = ThanksService(
        h.checklists, h.users, phrases, h.uow, admin_telegram_id=ADMIN_ID, clock=lambda: h.now
    )
    suggestion = await service.suggest(actor=h.boris, text="Gracias amigo")
    await service.decide(actor=h.admin, phrase_id=suggestion.phrase.id, approve=True)
    commits = h.uow.commits

    with pytest.raises(PhraseAlreadyDecidedError):
        await service.decide(actor=h.admin, phrase_id=suggestion.phrase.id, approve=False)

    assert phrases.phrases[suggestion.phrase.id].status is PhraseStatus.APPROVED
    assert h.uow.commits == commits


async def test_settings_show_the_admin_how_many_suggestions_wait(h: Harness) -> None:
    await h.service.suggest(actor=h.boris, text="Gracias amigo")
    await h.service.suggest(actor=h.carol, text="Merci beaucoup")

    assert await h.service.settings(h.admin) == SettingsView(can_suggest=True, pending=2)
    assert await h.service.settings(h.boris) == SettingsView(can_suggest=True)


async def test_without_an_admin_nobody_can_suggest() -> None:
    h = Harness(admin_telegram_id=None)

    assert await h.service.settings(h.admin) == SettingsView(can_suggest=False)
    with pytest.raises(SuggestionsOffError):
        await h.service.start_suggesting(h.boris)
    with pytest.raises(SuggestionsOffError):
        await h.service.suggest(actor=h.boris, text="Gracias amigo")
    with pytest.raises(PhraseNotFoundError):
        await h.service.next_suggestion(h.admin)


async def test_an_admin_who_never_started_the_bot_finds_suggestions_waiting() -> None:
    h = Harness(admin_telegram_id=777)

    suggestion = await h.service.suggest(actor=h.boris, text="Gracias amigo")

    assert suggestion.notify is None
    assert suggestion.phrase.status is PhraseStatus.PENDING
