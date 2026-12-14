from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.domain.entities import Checklist, Invitation, ListMember, User
from checklist_bot.domain.entities.invitation import hash_token
from checklist_bot.domain.enums import ListType, MemberRole
from checklist_bot.infrastructure.persistence.models import InvitationModel
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
)
from checklist_bot.infrastructure.persistence.repositories.invitation_repository import (
    SqlAlchemyInvitationRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)

type SessionFactory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


async def setup_list(session: AsyncSession) -> tuple[User, User, Checklist]:
    users = SqlAlchemyUserRepository(session)
    anna = User.register(telegram_id=1, first_name="Anna", username=None, now=NOW)
    boris = User.register(telegram_id=2, first_name="Boris", username=None, now=NOW)
    await users.add(anna)
    await users.add(boris)
    checklist = Checklist.create(
        name="Groceries", list_type=ListType.TODO, owner_id=anna.id, now=NOW
    )
    owner = ListMember.owner(list_id=checklist.id, user_id=anna.id, now=NOW)
    await SqlAlchemyChecklistRepository(session).add(checklist, owner)
    return anna, boris, checklist


async def test_invitation_is_found_by_the_hash_of_its_token(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        anna, _, checklist = await setup_list(session)
        invitation, token = Invitation.create(list_id=checklist.id, created_by=anna.id, now=NOW)
        await SqlAlchemyInvitationRepository(session).add(invitation)

    async with session_factory() as session:
        invitations = SqlAlchemyInvitationRepository(session)
        assert await invitations.get_by_token_hash(hash_token(token)) == invitation
        assert await invitations.get_by_token_hash(hash_token(token + "x")) is None
        stored = await session.scalar(select(InvitationModel.token_hash))
    assert stored == invitation.token_hash != token


async def test_only_the_first_acceptance_counts(session_factory: SessionFactory) -> None:
    """Two people tapping Join at once: both loaded it unaccepted, only one may win."""
    async with session_factory() as session, session.begin():
        anna, boris, checklist = await setup_list(session)
        invitation, _ = Invitation.create(list_id=checklist.id, created_by=anna.id, now=NOW)
        await SqlAlchemyInvitationRepository(session).add(invitation)

    first, second = replace(invitation), replace(invitation)
    first.accept(by=boris.id, now=NOW)
    second.accept(by=anna.id, now=NOW)
    async with session_factory() as session, session.begin():
        invitations = SqlAlchemyInvitationRepository(session)
        assert await invitations.mark_accepted(first) is True
        assert await invitations.mark_accepted(second) is False

    async with session_factory() as session:
        stored = await SqlAlchemyInvitationRepository(session).get_by_token_hash(
            invitation.token_hash
        )
    assert stored is not None
    assert stored.accepted_by == boris.id


async def test_token_hashes_are_unique(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        anna, _, checklist = await setup_list(session)
        invitations = SqlAlchemyInvitationRepository(session)
        invitation, _ = Invitation.create(list_id=checklist.id, created_by=anna.id, now=NOW)
        await invitations.add(invitation)
        with pytest.raises(IntegrityError):
            await invitations.add(replace(invitation, id=uuid4()))


async def test_deleting_a_list_deletes_its_invitations(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        anna, _, checklist = await setup_list(session)
        invitation, _ = Invitation.create(list_id=checklist.id, created_by=anna.id, now=NOW)
        await SqlAlchemyInvitationRepository(session).add(invitation)
        await SqlAlchemyChecklistRepository(session).delete(checklist.id)

        assert await session.scalar(select(func.count()).select_from(InvitationModel)) == 0


async def test_members_are_added_removed_and_lists_renamed(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        anna, boris, checklist = await setup_list(session)
        checklists = SqlAlchemyChecklistRepository(session)
        await checklists.add_member(
            ListMember.editor(list_id=checklist.id, user_id=boris.id, now=NOW)
        )
        checklist.rename("Weekly shop", now=NOW)
        await checklists.update(checklist)

    async with session_factory() as session, session.begin():
        checklists = SqlAlchemyChecklistRepository(session)
        assert [(m.user_id, m.role) for m in await checklists.members(checklist.id)] == [
            (anna.id, MemberRole.OWNER),
            (boris.id, MemberRole.EDITOR),
        ]
        assert (await checklists.get(checklist.id) or checklist).name == "Weekly shop"
        await checklists.remove_member(checklist.id, boris.id)

    async with session_factory() as session:
        assert (
            await SqlAlchemyChecklistRepository(session).get_member(checklist.id, boris.id) is None
        )
