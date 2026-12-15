"""Membership notices: best effort, whatever goes wrong with one recipient."""

from datetime import UTC, datetime

import pytest
from aiogram import Bot
from aiogram.exceptions import ClientDecodeError, TelegramRetryAfter
from aiogram.methods import SendMessage

from bot_harness import RecordingSession
from checklist_bot.domain.entities import User
from checklist_bot.presentation.telegram.messaging import notify

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
BORIS, CAROL = (
    User.register(telegram_id=n, first_name=name, username=None, now=NOW)
    for n, name in ((2, "Boris"), (3, "Carol"))
)


def slow_down() -> TelegramRetryAfter:
    return TelegramRetryAfter(
        method=SendMessage(chat_id=2, text=""), message="Too Many Requests", retry_after=0
    )


async def test_a_garbled_response_for_one_member_does_not_stop_the_others() -> None:
    session = RecordingSession()
    session.errors[SendMessage] = [
        ClientDecodeError("Failed to decode object", ValueError("not JSON"), "<html>502</html>")
    ]

    await notify(Bot("123456:TEST", session=session), [BORIS, CAROL], "👥 Anna left.")

    assert list(session.messages) == [(CAROL.telegram_id, 1)]


@pytest.mark.parametrize(("times", "boris_told"), [(1, True), (2, False)])
async def test_asked_to_slow_down_it_waits_and_tries_once_more(
    times: int, boris_told: bool
) -> None:
    session = RecordingSession()
    session.errors[SendMessage] = [slow_down() for _ in range(times)]

    await notify(Bot("123456:TEST", session=session), [BORIS, CAROL], "👥 Anna left.")

    told = {chat_id for chat_id, _ in session.messages}
    assert told == ({BORIS.telegram_id} if boris_told else set()) | {CAROL.telegram_id}
