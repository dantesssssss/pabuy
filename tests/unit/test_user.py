from datetime import UTC, datetime

from checklist_bot.domain.entities import User

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def make_user() -> User:
    return User.register(telegram_id=42, first_name="Anna", username="anna", now=NOW)


def test_update_profile_applies_changes_and_reports_them() -> None:
    user = make_user()

    changed = user.update_profile(first_name="Anna", username="anna_k")

    assert changed is True
    assert user.username == "anna_k"


def test_update_profile_handles_a_removed_username() -> None:
    user = make_user()

    assert user.update_profile(first_name="Anna", username=None) is True
    assert user.username is None


def test_update_profile_with_same_data_reports_no_change() -> None:
    user = make_user()

    assert user.update_profile(first_name="Anna", username="anna") is False
