from datetime import UTC, datetime, timedelta

import pytest

from checklist_bot.presentation.web.auth import signed_in_user
from telegram_init_data import signed_init_data

TOKEN = "123456:TEST-token"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def header(init_data: str) -> str:
    return f"tma {init_data}"


def test_init_data_telegram_signed_for_this_bot_names_who_opened_the_dashboard() -> None:
    init_data = signed_init_data(TOKEN, user_id=42, opened=NOW - timedelta(minutes=5))

    user = signed_in_user(header(init_data), bot_token=TOKEN, now=NOW)

    assert user is not None
    assert (user.id, user.first_name, user.username) == (42, "Anna", None)


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "tma ",
        "Bearer x",
        header("auth_date=1&hash=00"),
        header(signed_init_data("654321:OTHER-bot", user_id=42, opened=NOW)),
        header(signed_init_data(TOKEN, user_id=None, opened=NOW)),
        header(signed_init_data(TOKEN, user_id=42, opened=NOW - timedelta(hours=1, seconds=1))),
        header(signed_init_data(TOKEN, user_id=42, opened=NOW + timedelta(minutes=10))),
        header(signed_init_data(TOKEN, user_id=42, opened=NOW).replace("42", "43")),
        "tma %%%",
    ],
    ids=[
        "none",
        "empty",
        "no data",
        "other scheme",
        "bad hash",
        "another bot",
        "no user",
        "opened over an hour ago",
        "from the future",
        "user changed",
        "garbage",
    ],
)
def test_anything_else_signs_no_one_in(authorization: str | None) -> None:
    assert signed_in_user(authorization, bot_token=TOKEN, now=NOW) is None
