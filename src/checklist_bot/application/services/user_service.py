"""Use cases about users."""

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.repositories import UserRepository
from checklist_bot.application.interfaces.unit_of_work import UnitOfWork
from checklist_bot.domain.entities import User


class UserService:
    def __init__(self, users: UserRepository, uow: UnitOfWork, clock: Clock = utc_now) -> None:
        self._users = users
        self._uow = uow
        self._clock = clock

    async def ensure_registered(
        self, *, telegram_id: int, first_name: str, username: str | None
    ) -> User:
        """Return the user for a Telegram account, registering it on first contact.

        Safe to call on every update: an existing user is only written (and committed) when
        Telegram reports a different first name or username than the one stored, or to note
        that they were seen, at most hourly (``User.seen``).
        """
        user = await self._users.get_by_telegram_id(telegram_id)
        if user is None:
            user = User.register(
                telegram_id=telegram_id,
                first_name=first_name,
                username=username,
                now=self._clock(),
            )
            await self._users.add(user)
            await self._uow.commit()
        else:
            changed = user.update_profile(first_name=first_name, username=username)
            if user.seen(self._clock()) or changed:
                await self._users.update(user)
                await self._uow.commit()
        return user
