"""What a suggested thank-you phrase may be, and deciding on it."""

import unicodedata
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from checklist_bot.domain.entities import ThankYouPhrase
from checklist_bot.domain.entities.thank_you_phrase import MAX_PHRASE_LENGTH, phrase_key
from checklist_bot.domain.enums import PhraseStatus
from checklist_bot.domain.exceptions import InvalidPhraseError, PhraseAlreadyDecidedError

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def suggest(text: str) -> ThankYouPhrase:
    return ThankYouPhrase.suggest(text=text, by=uuid4(), now=NOW)


def test_a_suggestion_is_one_line_waiting_for_the_admin() -> None:
    phrase = suggest("  Merci\n  beaucoup ! 🙏 ")

    assert (phrase.text, phrase.status, phrase.decided_at) == (
        "Merci beaucoup ! 🙏",
        PhraseStatus.PENDING,
        None,
    )
    assert phrase.text_key == "merci beaucoup"


@pytest.mark.parametrize(
    ("text", "complaint"),
    [
        ("", "Send a thank-you"),
        (" \n ", "Send a thank-you"),
        ("a" * (MAX_PHRASE_LENGTH + 1), f"at most {MAX_PHRASE_LENGTH}"),
        ("🙏🙏", "needs words"),
        ("!!! 123", "needs words"),
        ("Merci\x07", "plain text"),
    ],
)
def test_a_suggestion_must_be_a_short_phrase_with_words(text: str, complaint: str) -> None:
    with pytest.raises(InvalidPhraseError, match=complaint):
        suggest(text)


def test_the_longest_phrase_allowed() -> None:
    assert suggest("a" * MAX_PHRASE_LENGTH).text == "a" * MAX_PHRASE_LENGTH


def decomposed(text: str) -> str:
    """As some keyboards type it: each accent after its letter, as a character of its own."""
    return unicodedata.normalize("NFD", text)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Merci !", "merci"),
        ("Dziękuję!", "DZIEKUJE"),
        ("Thank  you 🙏", "thank you!"),
        ("Cảm ơn!", decomposed("Cảm ơn")),
        ("Cảm ơn!", "cam on"),
        ("شكرًا!", "شكرا"),  # without the vowel mark
    ],
)
def test_phrases_are_the_same_whatever_their_case_accents_and_emoji(one: str, other: str) -> None:
    assert phrase_key(one) == phrase_key(other)


def test_marks_that_are_part_of_a_word_tell_phrases_apart() -> None:
    assert phrase_key("धन्यवाद") != phrase_key("धन्यवोद")  # another vowel sign
    assert " " not in phrase_key("धन्यवाद")  # one word


def test_letters_typed_with_a_separate_accent_count_as_one() -> None:
    typed = decomposed("Cảm ơn " * 7 + "nhiều lắm")
    assert len(typed) > MAX_PHRASE_LENGTH

    phrase = suggest(typed)

    assert phrase.text == unicodedata.normalize("NFC", typed)
    assert len(phrase.text) == 58


def test_a_suggestion_is_decided_once() -> None:
    added, rejected = suggest("Merci"), suggest("Gracias")
    later = NOW + timedelta(hours=1)

    added.approve(later)
    rejected.reject(later)

    assert (added.status, added.decided_at) == (PhraseStatus.APPROVED, later)
    assert (rejected.status, rejected.decided_at) == (PhraseStatus.REJECTED, later)
    with pytest.raises(PhraseAlreadyDecidedError, match="already added"):
        added.reject(later)
    with pytest.raises(PhraseAlreadyDecidedError, match="already rejected"):
        rejected.approve(later)
