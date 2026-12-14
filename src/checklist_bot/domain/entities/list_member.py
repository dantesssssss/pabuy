"""ListMember: a user's membership and role in a list."""

from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID

from checklist_bot.domain.enums import MemberRole
from checklist_bot.domain.exceptions import PermissionDeniedError


@dataclass(slots=True, kw_only=True, frozen=True)
class ListMember:
    list_id: UUID
    user_id: UUID
    role: MemberRole
    joined_at: datetime

    @classmethod
    def owner(cls, *, list_id: UUID, user_id: UUID, now: datetime) -> Self:
        return cls(list_id=list_id, user_id=user_id, role=MemberRole.OWNER, joined_at=now)

    @classmethod
    def editor(cls, *, list_id: UUID, user_id: UUID, now: datetime) -> Self:
        return cls(list_id=list_id, user_id=user_id, role=MemberRole.EDITOR, joined_at=now)

    @property
    def is_owner(self) -> bool:
        return self.role is MemberRole.OWNER

    # Every member may view, edit items and rename. Managing the list itself and its
    # membership is the owner's (docs/PROJECT_SPEC.md §2).

    def ensure_can_delete_list(self) -> None:
        if not self.is_owner:
            raise PermissionDeniedError("Only the owner of a list can delete it.")

    def ensure_can_invite(self) -> None:
        if not self.is_owner:
            raise PermissionDeniedError("Only the owner of a list can invite people.")

    def ensure_can_remove_members(self) -> None:
        if not self.is_owner:
            raise PermissionDeniedError("Only the owner of a list can remove members.")

    def ensure_can_leave(self) -> None:
        if self.is_owner:
            raise PermissionDeniedError(
                "As the owner you cannot leave this list. Delete it instead."
            )
