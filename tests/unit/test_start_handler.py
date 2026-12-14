from datetime import UTC, datetime

from checklist_bot.domain.entities import User
from checklist_bot.presentation.telegram.handlers.start import welcome_text


def test_welcome_text_escapes_the_users_name() -> None:
    user = User.register(
        telegram_id=42, first_name="<i>Eve</i> & co", username=None, now=datetime.now(UTC)
    )

    text = welcome_text(user)

    assert "&lt;i&gt;Eve&lt;/i&gt; &amp; co" in text
    assert "<i>" not in text
