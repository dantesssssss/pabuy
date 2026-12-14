from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.application.services.membership_service import MembershipService
from checklist_bot.domain.entities import MAX_LISTS_PER_USER, MAX_MEMBERS_PER_LIST, User
from checklist_bot.domain.entities.invitation import INVITATION_LIFETIME
from checklist_bot.domain.enums import ListType, MemberRole
from checklist_bot.domain.exceptions import (
    InvalidInvitationError,
    ListNotFoundError,
    MemberNotFoundError,
    PermissionDeniedError,
    TooManyListsError,
    TooManyMembersError,
)
from fakes import (
    FakeChecklistRepository,
    FakeInvitationRepository,
    FakeItemRepository,
    FakeUnitOfWork,
    FakeUserRepository,
)

START = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


class Harness:
    def __init__(self) -> None:
        self.now = START
        self.users = FakeUserRepository()
        items = FakeItemRepository()
        self.checklists = FakeChecklistRepository(items)
        self.invitations = FakeInvitationRepository()
        self.uow = FakeUnitOfWork()
        self.lists = ChecklistService(
            self.checklists, items, self.users, self.uow, clock=lambda: self.now
        )
        self.service = MembershipService(
            self.checklists, self.invitations, self.users, self.uow, clock=lambda: self.now
        )

    def user(self, telegram_id: int, name: str) -> User:
        user = User.register(telegram_id=telegram_id, first_name=name, username=None, now=START)
        self.users.users[telegram_id] = user
        return user

    async def new_list(self, owner: User, name: str = "Groceries") -> UUID:
        checklist = await self.lists.create_list(
            actor=owner, name=name, list_type=ListType.SHOPPING
        )
        return checklist.id

    async def invite(self, owner: User, list_id: UUID) -> str:
        _, token = await self.service.create_invitation(actor=owner, list_id=list_id)
        return token

    async def share(self, owner: User, list_id: UUID, *guests: User) -> None:
        for guest in guests:
            await self.service.accept_invitation(
                actor=guest, token=await self.invite(owner, list_id)
            )

    async def roles(self, list_id: UUID) -> dict[UUID, MemberRole]:
        return {m.user_id: m.role for m in await self.checklists.members(list_id)}


@pytest.fixture
def h() -> Harness:
    return Harness()


async def test_owner_invites_and_the_invitee_joins_as_editor(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    token = await h.invite(anna, list_id)

    preview = await h.service.preview_invitation(actor=boris, token=token)
    assert (preview.checklist.name, preview.inviter.id, preview.already_member) == (
        "Groceries",
        anna.id,
        False,
    )
    assert await h.roles(list_id) == {anna.id: MemberRole.OWNER}  # previewing changes nothing

    change, joined = await h.service.accept_invitation(actor=boris, token=token)

    assert joined is True
    assert [user.id for user in change.notify] == [anna.id]
    assert await h.roles(list_id) == {anna.id: MemberRole.OWNER, boris.id: MemberRole.EDITOR}
    [invitation] = h.invitations.invitations.values()
    assert (invitation.accepted_by, invitation.accepted_at) == (boris.id, START)


async def test_the_token_is_not_stored(h: Harness) -> None:
    anna = h.user(1, "Anna")
    token = await h.invite(anna, await h.new_list(anna))

    [invitation] = h.invitations.invitations.values()
    assert token not in repr(invitation)


async def test_editors_cannot_invite(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    await h.share(anna, list_id, boris)

    with pytest.raises(PermissionDeniedError):
        await h.service.create_invitation(actor=boris, list_id=list_id)


async def test_non_members_cannot_invite(h: Harness) -> None:
    anna, mallory = h.user(1, "Anna"), h.user(9, "Mallory")
    list_id = await h.new_list(anna)

    with pytest.raises(ListNotFoundError):
        await h.service.create_invitation(actor=mallory, list_id=list_id)


async def test_an_invitation_admits_one_person(h: Harness) -> None:
    anna, boris, carol = h.user(1, "Anna"), h.user(2, "Boris"), h.user(3, "Carol")
    list_id = await h.new_list(anna)
    token = await h.invite(anna, list_id)
    await h.service.accept_invitation(actor=boris, token=token)

    for attempt in (h.service.preview_invitation, h.service.accept_invitation):
        with pytest.raises(InvalidInvitationError, match="already been used"):
            await attempt(actor=carol, token=token)
    assert carol.id not in await h.roles(list_id)


async def test_expired_and_unknown_invitations_are_refused(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    token = await h.invite(anna, list_id)
    h.now += INVITATION_LIFETIME

    with pytest.raises(InvalidInvitationError, match="expired"):
        await h.service.accept_invitation(actor=boris, token=token)
    with pytest.raises(InvalidInvitationError, match="not valid"):
        await h.service.preview_invitation(actor=boris, token=token[:-1] + "x")
    assert boris.id not in await h.roles(list_id)


async def test_invitations_die_with_their_list(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    token = await h.invite(anna, list_id)
    await h.lists.delete_list(actor=anna, list_id=list_id)

    with pytest.raises(InvalidInvitationError):
        await h.service.accept_invitation(actor=boris, token=token)


async def test_a_member_opening_the_link_does_not_use_it_up(h: Harness) -> None:
    """The owner checking their own link, or a double tap on Join."""
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    token = await h.invite(anna, list_id)

    assert (await h.service.preview_invitation(actor=anna, token=token)).already_member
    _, joined = await h.service.accept_invitation(actor=anna, token=token)
    assert joined is False

    _, joined = await h.service.accept_invitation(actor=boris, token=token)
    assert joined is True
    _, joined_again = await h.service.accept_invitation(actor=boris, token=token)
    assert joined_again is False


async def test_a_full_list_gets_no_new_links_and_takes_no_one_in(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna)
    last = h.user(2, "Last")
    early_link = await h.invite(anna, list_id)
    guests = [h.user(100 + n, f"Guest {n}") for n in range(MAX_MEMBERS_PER_LIST - 1)]
    await h.share(anna, list_id, *guests)

    with pytest.raises(TooManyMembersError):
        await h.invite(anna, list_id)
    # Told before tapping Join, and again if they tap it anyway.
    with pytest.raises(TooManyMembersError):
        await h.service.preview_invitation(actor=last, token=early_link)
    with pytest.raises(TooManyMembersError):
        await h.service.accept_invitation(actor=last, token=early_link)


async def test_someone_in_too_many_lists_is_told_before_joining(h: Harness) -> None:
    anna, busy = h.user(1, "Anna"), h.user(2, "Busy")
    for n in range(MAX_LISTS_PER_USER):
        await h.new_list(busy, f"List {n}")
    token = await h.invite(anna, await h.new_list(anna))

    with pytest.raises(TooManyListsError):
        await h.service.preview_invitation(actor=busy, token=token)
    with pytest.raises(TooManyListsError):
        await h.service.accept_invitation(actor=busy, token=token)


async def test_members_are_listed_owner_first(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    h.now += timedelta(minutes=1)
    await h.share(anna, list_id, boris)

    view = await h.service.members(actor=boris, list_id=list_id)

    assert [(m.user.id, m.role) for m in view.members] == [
        (anna.id, MemberRole.OWNER),
        (boris.id, MemberRole.EDITOR),
    ]
    assert view.role is MemberRole.EDITOR


async def test_owner_removes_a_member_who_then_loses_access(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    await h.share(anna, list_id, boris)

    change = await h.service.remove_member(
        actor=anna, list_id=list_id, telegram_id=boris.telegram_id
    )

    assert [user.id for user in change.notify] == [boris.id]
    with pytest.raises(ListNotFoundError):
        await h.lists.view(actor=boris, list_id=list_id)


@pytest.mark.parametrize("step", ["confirmation", "removal"])
async def test_removal_rules(h: Harness, step: str) -> None:
    """The confirmation screen applies the same rules as the removal itself."""
    anna, boris, carol = h.user(1, "Anna"), h.user(2, "Boris"), h.user(3, "Carol")
    list_id = await h.new_list(anna)
    await h.share(anna, list_id, boris, carol)
    attempt = h.service.member_to_remove if step == "confirmation" else h.service.remove_member

    with pytest.raises(PermissionDeniedError):  # editors cannot remove
        await attempt(actor=boris, list_id=list_id, telegram_id=carol.telegram_id)
    with pytest.raises(PermissionDeniedError):  # nor can the owner be removed
        await attempt(actor=anna, list_id=list_id, telegram_id=anna.telegram_id)
    with pytest.raises(MemberNotFoundError):  # a user who is not a member
        await attempt(actor=anna, list_id=list_id, telegram_id=h.user(4, "Dave").telegram_id)
    with pytest.raises(MemberNotFoundError):  # an ID no one has
        await attempt(actor=anna, list_id=list_id, telegram_id=999)
    assert len(await h.roles(list_id)) == 3


async def test_editors_leave_and_the_rest_are_told(h: Harness) -> None:
    anna, boris, carol = h.user(1, "Anna"), h.user(2, "Boris"), h.user(3, "Carol")
    list_id = await h.new_list(anna)
    await h.share(anna, list_id, boris, carol)

    change = await h.service.leave(actor=boris, list_id=list_id)

    assert {user.id for user in change.notify} == {anna.id, carol.id}
    assert boris.id not in await h.roles(list_id)
    with pytest.raises(PermissionDeniedError):
        await h.service.leave(actor=anna, list_id=list_id)
