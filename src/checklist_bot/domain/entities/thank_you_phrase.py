"""A thank-you phrase a user suggests, which joins the random pick once the admin approves it."""

import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID, uuid4

from checklist_bot.domain.entities.text import normalize_text
from checklist_bot.domain.enums import PhraseStatus
from checklist_bot.domain.exceptions import InvalidPhraseError, PhraseAlreadyDecidedError

# A short phrase, like the file's: it is shown under the sender's name and the list's.
MAX_PHRASE_LENGTH = 60
# Suggestions a user may have waiting for the admin at once.
MAX_PENDING_SUGGESTIONS = 3


def phrase_key(text: str) -> str:
    """What makes two phrases the same: "Merci !" and "merci" are, emoji and accents aside.

    Accents are the marks placed on a letter (combining class above 0): "ę", "ả", Arabic
    vowel marks, a Devanagari virama. They are dropped however the text spells them, whole
    ("ả") or as a letter followed by the mark, as some keyboards type it. Marks that are
    part of the word, such as Devanagari vowel signs, are kept: "धन्यवाद" is not "धन्यवोद".
    """
    decomposed = unicodedata.normalize("NFKD", text).casefold().replace("ł", "l")
    kept = (
        ch if ch.isalnum() or unicodedata.category(ch).startswith("M") else " "
        for ch in decomposed
        if not unicodedata.combining(ch)
    )
    return " ".join("".join(kept).split())


@dataclass(slots=True, kw_only=True)
class ThankYouPhrase:
    id: UUID
    text: str
    text_key: str  # phrase_key(text), unique: a phrase is suggested once, whatever came of it
    status: PhraseStatus
    suggested_by: UUID
    created_at: datetime
    decided_at: datetime | None = None

    @classmethod
    def suggest(cls, *, text: str, by: UUID, now: datetime) -> Self:
        """A pending suggestion. Raises ``InvalidPhraseError`` unless the text is one line
        (whitespace is collapsed) of 1 to ``MAX_PHRASE_LENGTH`` characters, with a letter.
        Letters typed with a separate accent are stored, and counted, as one character."""
        phrase = unicodedata.normalize("NFC", normalize_text(text))
        if not phrase:
            raise InvalidPhraseError("Send a thank-you, or /cancel.")
        if len(phrase) > MAX_PHRASE_LENGTH:
            raise InvalidPhraseError(
                f"That is {len(phrase)} characters; a thank-you can have at most "
                f"{MAX_PHRASE_LENGTH}. Shorten it and send it again."
            )
        if any(unicodedata.category(ch) == "Cc" for ch in phrase):
            raise InvalidPhraseError("Send the thank-you as plain text.")
        if not any(ch.isalpha() for ch in phrase):
            raise InvalidPhraseError("A thank-you needs words, not only emoji or signs.")
        return cls(
            id=uuid4(),
            text=phrase,
            text_key=phrase_key(phrase),
            status=PhraseStatus.PENDING,
            suggested_by=by,
            created_at=now,
        )

    def approve(self, now: datetime) -> None:
        self._decide(PhraseStatus.APPROVED, now)

    def reject(self, now: datetime) -> None:
        self._decide(PhraseStatus.REJECTED, now)

    def _decide(self, status: PhraseStatus, now: datetime) -> None:
        if self.status is not PhraseStatus.PENDING:
            outcome = "added" if self.status is PhraseStatus.APPROVED else "rejected"
            raise PhraseAlreadyDecidedError(f"This suggestion was already {outcome}.")
        self.status = status
        self.decided_at = now
