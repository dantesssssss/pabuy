from datetime import UTC, datetime, timedelta

from checklist_bot.application.services.user_service import UserService
from fakes import FakeUnitOfWork, FakeUserRepository

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


class Harness:
    def __init__(self) -> None:
        self.now = NOW
        self.repository = FakeUserRepository()
        self.uow = FakeUnitOfWork()
        self.service = UserService(self.repository, self.uow, clock=lambda: self.now)


async def test_first_contact_registers_and_commits() -> None:
    h = Harness()

    user = await h.service.ensure_registered(telegram_id=42, first_name="Anna", username="anna")

    assert h.repository.users[42] == user
    assert user.created_at == NOW
    assert (h.repository.writes, h.uow.commits) == (1, 1)


async def test_repeat_contact_returns_the_same_user_without_writing() -> None:
    h = Harness()
    first = await h.service.ensure_registered(telegram_id=42, first_name="Anna", username="anna")

    again = await h.service.ensure_registered(telegram_id=42, first_name="Anna", username="anna")

    assert again == first
    assert (h.repository.writes, h.uow.commits) == (1, 1)


async def test_changed_profile_is_saved_and_committed() -> None:
    h = Harness()
    first = await h.service.ensure_registered(telegram_id=42, first_name="Anna", username="anna")

    updated = await h.service.ensure_registered(telegram_id=42, first_name="Anna K", username=None)

    assert updated.id == first.id
    assert h.repository.users[42].first_name == "Anna K"
    assert h.repository.users[42].username is None
    assert (h.repository.writes, h.uow.commits) == (2, 2)


async def test_a_returning_user_is_noted_as_seen_at_most_hourly() -> None:
    h = Harness()
    await h.service.ensure_registered(telegram_id=42, first_name="Anna", username="anna")

    h.now = NOW + timedelta(minutes=30)
    await h.service.ensure_registered(telegram_id=42, first_name="Anna", username="anna")
    assert (h.repository.writes, h.uow.commits) == (1, 1)

    h.now = NOW + timedelta(hours=2)
    await h.service.ensure_registered(telegram_id=42, first_name="Anna", username="anna")
    assert (h.repository.writes, h.uow.commits) == (2, 2)
    assert h.repository.users[42].last_seen_at == NOW + timedelta(hours=2)
