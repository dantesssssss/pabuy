"""Mini App init data signed as Telegram signs it, for the dashboard's tests.

Written from Telegram's documentation, not from aiogram's check, so the tests show the bot
accepts what Telegram really sends:
https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
"""

import hashlib
import hmac
import json
from datetime import datetime
from urllib.parse import urlencode


def signed_init_data(bot_token: str, *, user_id: int | None, opened: datetime) -> str:
    fields = {"auth_date": str(int(opened.timestamp())), "query_id": "AAHtest"}
    if user_id is not None:
        fields["user"] = json.dumps({"id": user_id, "first_name": "Anna"}, separators=(",", ":"))
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)
