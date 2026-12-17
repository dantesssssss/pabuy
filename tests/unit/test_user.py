from datetime import UTC, datetime, timedelta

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


def test_last_seen_moves_only_once_it_is_an_hour_old() -> None:
    user = make_user()
    assert user.last_seen_at == NOW  # registering is being seen

    assert user.seen(NOW + timedelta(minutes=59)) is False
    assert user.last_seen_at == NOW
    assert user.seen(NOW + timedelta(hours=1)) is True
    assert user.last_seen_at == NOW + timedelta(hours=1)


def test_a_user_never_seen_is_seen_at_once() -> None:
    user = make_user()
    user.last_seen_at = None  # registered before last_seen_at was recorded

    assert user.seen(NOW) is True
    assert user.last_seen_at == NOW
