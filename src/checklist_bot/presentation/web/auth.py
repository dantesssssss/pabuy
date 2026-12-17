"""Who opened the dashboard: the init data Telegram signs with the bot's token.

The page sends ``Telegram.WebApp.initData`` with every request, as ``Authorization: tma
<init data>``. Its signature proves Telegram made it for this bot and this user; its
``auth_date`` says when the dashboard was opened, so a copy is good for
``INIT_DATA_MAX_AGE`` only. No cookies: there is nothing another site could have a browser
send along.
"""

from datetime import datetime, timedelta

from aiogram.utils.web_app import WebAppUser, safe_parse_webapp_init_data

SCHEME = "tma "
# Reopening the dashboard from the bot gives new init data.
INIT_DATA_MAX_AGE = timedelta(hours=1)
# A phone's clock may run a little ahead of the server's.
CLOCK_SKEW = timedelta(minutes=5)


def signed_in_user(
    authorization: str | None, *, bot_token: str, now: datetime
) -> WebAppUser | None:
    """Who opened the dashboard, as Telegram signed it, or None: no init data, a signature
    that is not the bot's, no user, or opened too long ago."""
    if authorization is None or not authorization.startswith(SCHEME):
        return None
    try:
        data = safe_parse_webapp_init_data(bot_token, authorization.removeprefix(SCHEME))
    except ValueError:  # a bad signature, or a malformed field (pydantic's errors are too)
        return None
    if data.user is None:
        return None
    if not now - INIT_DATA_MAX_AGE <= data.auth_date <= now + CLOCK_SKEW:
        return None
    return data.user
