"""Use cases about who belongs to a list: invitations, joining, leaving, removing.

Membership is what grants access to a list, so every rule here is checked against the
database, never against what a button claims.
"""

from uuid import UUID

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.repositories import (
    ChecklistRepository,
    InvitationRepository,
    UserRepository,
)
from checklist_bot.application.interfaces.unit_of_work import UnitOfWork
from checklist_bot.application.read_models import (
    InvitationPreview,
    ListChange,
    MemberEntry,
    MembersView,
)
from checklist_bot.application.services.access import (
    ensure_room_for_another_list,
    require_membership,
)
from checklist_bot.domain.entities import (
    MAX_MEMBERS_PER_LIST,
    Checklist,
    Invitation,
    ListMember,
    User,
)
from checklist_bot.domain.entities.invitation import hash_token
from checklist_bot.domain.exceptions import (
    InvalidInvitationError,
    MemberNotFoundError,
    PermissionDeniedError,
    TooManyMembersError,
)


class MembershipService:
    def __init__(
        self,
        checklists: ChecklistRepository,
        invitations: InvitationRepository,
        users: UserRepository,
        uow: UnitOfWork,
        clock: Clock = utc_now,
    ) -> None:
        self._checklists = checklists
        self._invitations = invitations
        self._users = users
        self._uow = uow
        self._clock = clock

    async def members(self, *, actor: User, list_id: UUID) -> MembersView:
        checklist, me = await require_membership(self._checklists, actor, list_id)
        members = await self._checklists.members(list_id)
        users = {user.id: user for user in await self._users.get_many([m.user_id for m in members])}
        return MembersView(
            checklist=checklist,
            role=me.role,
            members=[
                MemberEntry(user=users[member.user_id], role=member.role)
                for member in members
                if member.user_id in users
            ],
        )

    async def create_invitation(self, *, actor: User, list_id: UUID) -> tuple[Checklist, str]:
        """Owner only. Returns the list and the invitation token for the deep link."""
        checklist, me = await require_membership(self._checklists, actor, list_id)
        me.ensure_can_invite()
        await self._members_if_room(list_id)
        invitation, token = Invitation.create(
            list_id=list_id, created_by=actor.id, now=self._clock()
        )
        await self._invitations.add(invitation)
        await self._uow.commit()
        return checklist, token

    async def preview_invitation(self, *, actor: User, token: str) -> InvitationPreview:
        """What opening the link shows. Changes nothing: joining needs a second tap."""
        invitation, checklist = await self._find_invitation(token)
        already_member = await self._checklists.get_member(checklist.id, actor.id) is not None
        if not already_member:
            # Everything joining would check, so no one taps Join only to be refused.
            invitation.ensure_usable(self._clock())
            await ensure_room_for_another_list(self._checklists, actor)
            await self._members_if_room(checklist.id)
        [inviter] = await self._users.get_many([invitation.created_by])
        return InvitationPreview(
            checklist=checklist, inviter=inviter, already_member=already_member
        )

    async def accept_invitation(self, *, actor: User, token: str) -> tuple[ListChange, bool]:
        """Make ``actor`` an editor. Returns the change and whether they newly joined.

        A member who opens the link again (or taps Join twice) is not an error, and does
        not use up the invitation.
        """
        invitation, checklist = await self._find_invitation(token)
        if await self._checklists.get_member(checklist.id, actor.id) is not None:
            return ListChange(checklist=checklist, notify=[]), False

        now = self._clock()
        invitation.accept(by=actor.id, now=now)
        await ensure_room_for_another_list(self._checklists, actor)
        # Count under the lock, or two people joining at once could both take the last place.
        await self._checklists.lock(checklist.id)
        members = await self._members_if_room(checklist.id)
        if not await self._invitations.mark_accepted(invitation):
            raise InvalidInvitationError(
                "This invitation has already been used. Ask for a new one."
            )
        await self._checklists.add_member(
            ListMember.editor(list_id=checklist.id, user_id=actor.id, now=now)
        )
        await self._uow.commit()
        others = await self._users.get_many([m.user_id for m in members])
        return ListChange(checklist=checklist, notify=others), True

    async def member_to_remove(
        self, *, actor: User, list_id: UUID, telegram_id: int
    ) -> tuple[Checklist, User]:
        """The list and the member the owner asks to remove, if the removal is allowed.

        ``telegram_id`` comes from callback data, so it may name anyone, or no one.
        """
        checklist, me = await require_membership(self._checklists, actor, list_id)
        me.ensure_can_remove_members()
        target = await self._users.get_by_telegram_id(telegram_id)
        member = None if target is None else await self._checklists.get_member(list_id, target.id)
        if target is None or member is None:
            raise MemberNotFoundError
        if member.is_owner:
            raise PermissionDeniedError("The owner cannot be removed from their list.")
        return checklist, target

    async def remove_member(self, *, actor: User, list_id: UUID, telegram_id: int) -> ListChange:
        """Owner only. Returns the change; the removed user is the one to notify."""
        checklist, target = await self.member_to_remove(
            actor=actor, list_id=list_id, telegram_id=telegram_id
        )
        await self._checklists.remove_member(list_id, target.id)
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=[target])

    async def leave(self, *, actor: User, list_id: UUID) -> ListChange:
        """Editors only. Returns the change; the remaining members are the ones to notify."""
        checklist, me = await require_membership(self._checklists, actor, list_id)
        me.ensure_can_leave()
        await self._checklists.remove_member(list_id, actor.id)
        await self._uow.commit()
        remaining = await self._checklists.members(list_id)
        others = await self._users.get_many([m.user_id for m in remaining])
        return ListChange(checklist=checklist, notify=others)

    async def _find_invitation(self, token: str) -> tuple[Invitation, Checklist]:
        invitation = await self._invitations.get_by_token_hash(hash_token(token))
        checklist = None if invitation is None else await self._checklists.get(invitation.list_id)
        if invitation is None or checklist is None:
            raise InvalidInvitationError
        return invitation, checklist

    async def _members_if_room(self, list_id: UUID) -> list[ListMember]:
        """The list's members. Raises ``TooManyMembersError`` if no one else can join."""
        members = await self._checklists.members(list_id)
        if len(members) >= MAX_MEMBERS_PER_LIST:
            raise TooManyMembersError(
                f"This list already has {MAX_MEMBERS_PER_LIST} members, the most it can have."
            )
        return members
