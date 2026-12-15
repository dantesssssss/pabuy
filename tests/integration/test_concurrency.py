"""Two members acting at the same moment, each in their own session, on real SQLite.

A change that depends on what it reads (a count checked against a cap, an item's state) is
only safe if the reading happens under the write lock; otherwise both requests can read
before either writes. A ``Meeting`` holds each request at the point where it has read, until
the other has read too, which makes that interleaving certain. When the other request cannot
get there because it is waiting for the write lock, the first goes on after a short wait.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.read_models import ListChange
from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.application.services.membership_service import MembershipService
from checklist_bot.domain.entities import (
    MAX_ACTIVE_ITEMS,
    MAX_MEMBERS_PER_LIST,
    ListItem,
    ListMember,
    User,
)
from checklist_bot.domain.enums import ListType
from checklist_bot.domain.exceptions import ListFullError, TooManyMembersError
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.invitation_repository import (
    SqlAlchemyInvitationRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from checklist_bot.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork

type SessionFactory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


class Meeting:
    def __init__(self) -> None:
        self.item_updates = 0
        self._arrived = 0
        self._both = asyncio.Event()

    async def wait_for_the_other(self) -> None:
        self._arrived += 1
        if self._arrived == 2:
            self._both.set()
        # On timeout, the other request is waiting for the write lock.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._both.wait(), timeout=0.3)


class MeetingChecklists(SqlAlchemyChecklistRepository):
    """Meets after reading a list's members."""

    def __init__(self, session: AsyncSession, meeting: Meeting) -> None:
        super().__init__(session)
        self._meeting = meeting

    async def members(self, list_id: UUID) -> list[ListMember]:
        members = await super().members(list_id)
        await self._meeting.wait_for_the_other()
        return members


class MeetingItems(SqlAlchemyItemRepository):
    """Meets after counting open items, and before writing an item's new state."""

    def __init__(self, session: AsyncSession, meeting: Meeting) -> None:
        super().__init__(session)
        self._meeting = meeting

    async def count_active(self, list_id: UUID) -> int:
        count = await super().count_active(list_id)
        await self._meeting.wait_for_the_other()
        return count

    async def update(self, item: ListItem) -> None:
        self._meeting.item_updates += 1
        await self._meeting.wait_for_the_other()
        await super().update(item)


class Bot:
    """Runs each use case in a session of its own, like one Telegram update."""

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    async def lists[T](
        self, use_case: Callable[[ChecklistService], Awaitable[T]], meeting: Meeting | None = None
    ) -> T:
        async with self._session_factory() as session:
            checklists, items = (
                (SqlAlchemyChecklistRepository(session), SqlAlchemyItemRepository(session))
                if meeting is None
                else (MeetingChecklists(session, meeting), MeetingItems(session, meeting))
            )
            service = ChecklistService(
                checklists,
                items,
                SqlAlchemyUserRepository(session),
                SqlAlchemyUnitOfWork(session),
            )
            return await use_case(service)

    async def members[T](
        self, use_case: Callable[[MembershipService], Awaitable[T]], meeting: Meeting | None = None
    ) -> T:
        async with self._session_factory() as session:
            checklists = (
                SqlAlchemyChecklistRepository(session)
                if meeting is None
                else MeetingChecklists(session, meeting)
            )
            service = MembershipService(
                checklists,
                SqlAlchemyInvitationRepository(session),
                SqlAlchemyUserRepository(session),
                SqlAlchemyUnitOfWork(session),
            )
            return await use_case(service)

    async def user(self, telegram_id: int) -> User:
        async with self._session_factory() as session, session.begin():
            user = User.register(telegram_id=telegram_id, first_name="U", username=None, now=NOW)
            await SqlAlchemyUserRepository(session).add(user)
            return user

    async def invite(self, owner: User, list_id: UUID) -> str:
        async def create(service: MembershipService) -> str:
            _, token = await service.create_invitation(actor=owner, list_id=list_id)
            return token

        return await self.members(create)

    async def join(self, guest: User, token: str, meeting: Meeting | None = None) -> None:
        async def accept(service: MembershipService) -> None:
            await service.accept_invitation(actor=guest, token=token)

        await self.members(accept, meeting)

    async def shared_list(self, owner: User, *guests: User) -> UUID:
        async def create(service: ChecklistService) -> UUID:
            checklist = await service.create_list(
                actor=owner, name="Groceries", list_type=ListType.SHOPPING
            )
            return checklist.id

        list_id = await self.lists(create)
        for guest in guests:
            await self.join(guest, await self.invite(owner, list_id))
        return list_id

    async def items(self, actor: User, list_id: UUID) -> list[ListItem]:
        async def view(service: ChecklistService) -> list[ListItem]:
            return (await service.view(actor=actor, list_id=list_id)).items

        return await self.lists(view)


async def test_two_members_adding_at_once_cannot_exceed_the_item_cap(
    session_factory: SessionFactory,
) -> None:
    bot = Bot(session_factory)
    anna, boris = await bot.user(1), await bot.user(2)
    list_id = await bot.shared_list(anna, boris)
    batch = MAX_ACTIVE_ITEMS // 2 + 5  # each fits alone, both together do not
    meeting = Meeting()

    async def add(who: User) -> None:
        async def use_case(service: ChecklistService) -> None:
            titles = [f"{who.telegram_id}: item {n}" for n in range(batch)]
            await service.add_items(actor=who, list_id=list_id, titles=titles)

        await bot.lists(use_case, meeting)

    results = await asyncio.gather(add(anna), add(boris), return_exceptions=True)

    assert [type(result) for result in results].count(ListFullError) == 1, results
    positions = [item.position for item in await bot.items(anna, list_id)]
    assert positions == list(range(1, batch + 1))


async def test_two_people_joining_at_once_cannot_exceed_the_member_cap(
    session_factory: SessionFactory,
) -> None:
    bot = Bot(session_factory)
    anna = await bot.user(1)
    guests = [await bot.user(100 + n) for n in range(MAX_MEMBERS_PER_LIST - 2)]
    list_id = await bot.shared_list(anna, *guests)  # one place left
    carol, dave = await bot.user(3), await bot.user(4)
    tokens = [await bot.invite(anna, list_id), await bot.invite(anna, list_id)]
    meeting = Meeting()

    results = await asyncio.gather(
        bot.join(carol, tokens[0], meeting),
        bot.join(dave, tokens[1], meeting),
        return_exceptions=True,
    )

    assert [type(result) for result in results].count(TooManyMembersError) == 1, results

    async def count(service: MembershipService) -> int:
        return len((await service.members(actor=anna, list_id=list_id)).members)

    assert await bot.members(count) == MAX_MEMBERS_PER_LIST


async def test_two_members_ticking_the_same_item_tick_it_once(
    session_factory: SessionFactory,
) -> None:
    bot = Bot(session_factory)
    anna, boris = await bot.user(1), await bot.user(2)
    list_id = await bot.shared_list(anna, boris)

    async def add(service: ChecklistService) -> list[ListItem]:
        _, items = await service.add_items(actor=anna, list_id=list_id, titles=["Milk"])
        return items

    [milk] = await bot.lists(add)
    meeting = Meeting()

    async def tick(who: User) -> None:
        async def use_case(service: ChecklistService) -> None:
            await service.set_item_completed(actor=who, item_id=milk.id, completed=True)

        await bot.lists(use_case, meeting)

    await asyncio.gather(tick(anna), tick(boris))

    # The second tick finds the item done and changes nothing, so the first keeps the credit.
    assert meeting.item_updates == 1
    [milk] = await bot.items(anna, list_id)
    assert milk.is_completed


async def test_someone_joining_while_the_list_is_deleted_is_told_or_kept_out(
    session_factory: SessionFactory,
) -> None:
    bot = Bot(session_factory)
    anna, carol = await bot.user(1), await bot.user(3)
    list_id = await bot.shared_list(anna)
    token = await bot.invite(anna, list_id)
    meeting = Meeting()

    async def delete(service: ChecklistService) -> ListChange:
        return await service.delete_list(actor=anna, list_id=list_id)

    deleted, joined = await asyncio.gather(
        bot.lists(delete, meeting), bot.join(carol, token, meeting), return_exceptions=True
    )

    assert isinstance(deleted, ListChange), deleted
    carol_got_in = joined is None
    assert carol_got_in == (carol.id in {user.id for user in deleted.notify}), joined
