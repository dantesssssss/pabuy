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

    @property
    def is_owner(self) -> bool:
        return self.role is MemberRole.OWNER

    def ensure_can_delete_list(self) -> None:
        if not self.is_owner:
            raise PermissionDeniedError("Only the owner of a list can delete it.")
