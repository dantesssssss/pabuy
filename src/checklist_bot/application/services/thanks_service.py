"""Members thanking whoever ticked items off: a thank-you in a random language, or a
message of their own; and thank-you phrases users suggest for the admin to approve.

Thanking stores nothing. The buttons carry a list ID and the recipient's Telegram ID, which
a modified client can forge, so both people are checked against the database on every
step: a thank-you only ever reaches someone who shares a list with its sender.

The admin is the person whose Telegram ID the server is configured with
(``admin_telegram_id``); without one, nobody can suggest phrases. Decisions check the actor's
Telegram ID on every tap, since anyone can send a button's data.
"""

import secrets
from collections.abc import Callable, Sequence
from uuid import UUID

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.repositories import (
    ChecklistRepository,
    ThankYouPhraseRepository,
    UserRepository,
)
from checklist_bot.application.interfaces.unit_of_work import UnitOfWork
from checklist_bot.application.read_models import (
    PhraseDecision,
    SettingsView,
    Suggestion,
    Thanks,
)
from checklist_bot.application.services.access import require_membership
from checklist_bot.domain.entities import Checklist, ThankYouPhrase, User
from checklist_bot.domain.entities.thank_you_phrase import MAX_PENDING_SUGGESTIONS, phrase_key
from checklist_bot.domain.entities.thanks import thanks_message
from checklist_bot.domain.exceptions import (
    InvalidPhraseError,
    MemberNotFoundError,
    PhraseAlreadyDecidedError,
    PhraseNotFoundError,
    SuggestionsOffError,
    ThanksOutOfDateError,
    TooManySuggestionsError,
)
from checklist_bot.domain.thank_you_phrases import APPROVED_PHRASES_FROM, THANK_YOU_PHRASES

ALREADY_THERE = "That thank-you is already there, or was suggested before. Try another, or /cancel."


class ThanksService:
    def __init__(
        self,
        checklists: ChecklistRepository,
        users: UserRepository,
        phrases: ThankYouPhraseRepository,
        uow: UnitOfWork,
        *,
        admin_telegram_id: int | None = None,
        clock: Clock = utc_now,
        pick: Callable[[int], int] = secrets.randbelow,
    ) -> None:
        """``pick(n)`` returns a number from 0 to n - 1: which phrase to suggest."""
        self._checklists = checklists
        self._users = users
        self._phrases = phrases
        self._uow = uow
        self._admin = admin_telegram_id
        self._clock = clock
        self._pick = pick

    async def preview(
        self, *, actor: User, list_id: UUID, telegram_id: int, instead_of: int | None = None
    ) -> Thanks:
        """A thank-you in a random language, for the actor to see before sending it; with
        ``instead_of``, one other than that phrase. Approved suggestions are picked too."""
        checklist, recipient = await self.recipient(
            actor=actor, list_id=list_id, telegram_id=telegram_id
        )
        approved = await self._phrases.approved_texts()
        count = len(THANK_YOU_PHRASES) + len(approved)
        skip = None if instead_of is None else _position(instead_of, approved)
        if skip is not None and count > 1:
            position = self._pick(count - 1)
            position += position >= skip  # every phrase but that one, equally likely
        else:
            position = self._pick(count)
        return Thanks(
            checklist=checklist,
            recipient=recipient,
            text=_at(position, approved),
            index=_index(position),
        )

    async def thank(self, *, actor: User, list_id: UUID, telegram_id: int, index: int) -> Thanks:
        """The thank-you the actor was shown, to send now."""
        checklist, recipient = await self.recipient(
            actor=actor, list_id=list_id, telegram_id=telegram_id
        )
        text = _phrase(index, await self._phrases.approved_texts())
        if text is None:
            raise ThanksOutOfDateError
        return Thanks(checklist=checklist, recipient=recipient, text=text, index=index)

    async def message(self, *, actor: User, list_id: UUID, telegram_id: int, text: str) -> Thanks:
        """The actor's own message, to send now. Raises ``InvalidThanksMessageError`` for an
        empty or overlong one."""
        checklist, recipient = await self.recipient(
            actor=actor, list_id=list_id, telegram_id=telegram_id
        )
        return Thanks(checklist=checklist, recipient=recipient, text=thanks_message(text))

    async def recipient(
        self, *, actor: User, list_id: UUID, telegram_id: int
    ) -> tuple[Checklist, User]:
        """The list, and the member the actor wants to thank: another member of that list.

        ``telegram_id`` comes from callback data, so it may name anyone, or no one.
        """
        checklist, _ = await require_membership(self._checklists, actor, list_id)
        recipient = await self._users.get_by_telegram_id(telegram_id)
        if (
            recipient is None
            or recipient.id == actor.id
            or await self._checklists.get_member(list_id, recipient.id) is None
        ):
            raise MemberNotFoundError
        return checklist, recipient

    async def settings(self, actor: User) -> SettingsView:
        pending = await self._phrases.pending_count() if self._is_admin(actor) else None
        return SettingsView(can_suggest=self._admin is not None, pending=pending)

    async def start_suggesting(self, actor: User) -> None:
        """Check the actor may suggest a phrase now, before asking them for one."""
        if self._admin is None:
            raise SuggestionsOffError
        if not self._is_admin(actor):
            await self._check_pending(actor)

    async def suggest(self, *, actor: User, text: str) -> Suggestion:
        """Save the actor's phrase for the admin to decide on; the admin's own is added at
        once. Raises ``InvalidPhraseError`` for one that breaks the rules or is there already
        (even if rejected), and ``TooManySuggestionsError`` past ``MAX_PENDING_SUGGESTIONS``."""
        if self._admin is None:
            raise SuggestionsOffError
        now = self._clock()
        phrase = ThankYouPhrase.suggest(text=text, by=actor.id, now=now)
        if phrase.text_key in {phrase_key(text) for text in THANK_YOU_PHRASES}:
            raise InvalidPhraseError(ALREADY_THERE)
        is_admin = self._is_admin(actor)
        if is_admin:
            phrase.approve(now)
        else:
            await self._check_pending(actor)
        if not await self._phrases.add(phrase):
            raise InvalidPhraseError(ALREADY_THERE)
        await self._uow.commit()
        admin = None if is_admin else await self._users.get_by_telegram_id(self._admin)
        return Suggestion(phrase=phrase, suggester=actor, notify=admin)

    async def next_suggestion(self, actor: User) -> Suggestion | None:
        """For the admin: the suggestion waiting longest, if any."""
        self._require_admin(actor)
        phrase = await self._phrases.oldest_pending()
        if phrase is None:
            return None
        return Suggestion(phrase=phrase, suggester=await self._suggester(phrase))

    async def decide(self, *, actor: User, phrase_id: UUID, approve: bool) -> PhraseDecision:
        """The admin adds the suggestion to the phrases picked from, or rejects it. Raises
        ``PhraseAlreadyDecidedError`` if it was decided before."""
        self._require_admin(actor)
        phrase = await self._phrases.get(phrase_id)
        if phrase is None:
            raise PhraseNotFoundError
        if approve:
            phrase.approve(self._clock())
        else:
            phrase.reject(self._clock())
        if not await self._phrases.decide(phrase):
            raise PhraseAlreadyDecidedError
        await self._uow.commit()
        return PhraseDecision(
            phrase=phrase,
            suggester=await self._suggester(phrase),
            pending=await self._phrases.pending_count(),
        )

    def _is_admin(self, actor: User) -> bool:
        return self._admin is not None and actor.telegram_id == self._admin

    def _require_admin(self, actor: User) -> None:
        """Anyone else is told there is no such suggestion: the IDs in buttons can be forged."""
        if not self._is_admin(actor):
            raise PhraseNotFoundError

    async def _check_pending(self, actor: User) -> None:
        if await self._phrases.pending_count(actor.id) >= MAX_PENDING_SUGGESTIONS:
            raise TooManySuggestionsError(
                f"You have {MAX_PENDING_SUGGESTIONS} suggestions waiting for approval. "
                "Suggest more once they are decided."
            )

    async def _suggester(self, phrase: ThankYouPhrase) -> User:
        # Deleting a user deletes their suggestions (ON DELETE CASCADE), so they exist.
        [suggester] = await self._users.get_many([phrase.suggested_by])
        return suggester


def _phrase(index: int, approved: Sequence[str]) -> str | None:
    """The phrase with this number, or None if there is none (the button is out of date)."""
    position = _position(index, approved)
    return None if position is None else _at(position, approved)


def _at(position: int, approved: Sequence[str]) -> str:
    """The phrase at ``position`` among the file's phrases followed by the approved ones."""
    files = len(THANK_YOU_PHRASES)
    return THANK_YOU_PHRASES[position] if position < files else approved[position - files]


def _position(index: int, approved: Sequence[str]) -> int | None:
    """Where the phrase numbered ``index`` is among the file's phrases followed by the
    approved ones."""
    if 0 <= index < len(THANK_YOU_PHRASES):
        return index
    if 0 <= index - APPROVED_PHRASES_FROM < len(approved):
        return len(THANK_YOU_PHRASES) + index - APPROVED_PHRASES_FROM
    return None


def _index(position: int) -> int:
    """The number of the phrase at ``position``, which ``_position`` turns back."""
    files = len(THANK_YOU_PHRASES)
    return position if position < files else APPROVED_PHRASES_FROM + position - files
