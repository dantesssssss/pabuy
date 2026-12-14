from dataclasses import replace
from datetime import UTC, datetime

from checklist_bot.application.services.user_service import UserService
from checklist_bot.domain.entities import User

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


class FakeUserRepository:
    """In-memory repository. Stores copies, so unsaved mutations are not persisted."""

    def __init__(self) -> None:
        self.users: dict[int, User] = {}
        self.writes = 0

    async def get_by_telegram_id(self, telegram_id: int) -> User | None:
        user = self.users.get(telegram_id)
        return None if user is None else replace(user)

    async def add(self, user: User) -> None:
        self.users[user.telegram_id] = replace(user)
        self.writes += 1

    async def update(self, user: User) -> None:
        self.users[user.telegram_id] = replace(user)
        self.writes += 1


class FakeUnitOfWork:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class Harness:
    def __init__(self) -> None:
        self.repository = FakeUserRepository()
        self.uow = FakeUnitOfWork()
        self.service = UserService(self.repository, self.uow, clock=lambda: NOW)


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
