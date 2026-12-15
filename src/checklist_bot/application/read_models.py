"""Read-only views returned by queries and services, shaped for display."""

from dataclasses import dataclass
from uuid import UUID

from checklist_bot.domain.entities import Checklist, ListItem, User
from checklist_bot.domain.enums import ListType, MemberRole


@dataclass(frozen=True, slots=True, kw_only=True)
class ChecklistSummary:
    """One line of a user's list overview."""

    id: UUID
    name: str
    list_type: ListType
    role: MemberRole
    total_items: int
    done_items: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ChecklistView:
    """A list with everything needed to display it to one of its members."""

    checklist: Checklist
    role: MemberRole
    items: list[ListItem]  # ordered by position
    members: dict[UUID, User]

    @property
    def active_items(self) -> list[ListItem]:
        return [item for item in self.items if not item.is_completed]

    @property
    def done_items(self) -> list[ListItem]:
        return [item for item in self.items if item.is_completed]

    def recently_done(self, limit: int) -> list[ListItem]:
        """The ``limit`` most recently completed items, in list order."""
        recent = sorted(
            self.done_items,
            key=lambda item: item.completed_at or item.updated_at,
            reverse=True,
        )[:limit]
        return sorted(recent, key=lambda item: item.position)

    @property
    def is_shared(self) -> bool:
        return len(self.members) > 1


@dataclass(frozen=True, slots=True, kw_only=True)
class MemberEntry:
    user: User
    role: MemberRole


@dataclass(frozen=True, slots=True, kw_only=True)
class MembersView:
    """Who belongs to a list, as seen by one of its members (``role`` is theirs)."""

    checklist: Checklist
    role: MemberRole
    members: list[MemberEntry]  # the owner first, then in joining order


@dataclass(frozen=True, slots=True, kw_only=True)
class InvitationPreview:
    """What the person opening an invitation link is asked to join."""

    checklist: Checklist
    inviter: User
    already_member: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ListChange:
    """A committed change to a list, and the members who should be told about it.

    ``notify`` never includes the member who made the change, and is empty when nothing
    actually changed.
    """

    checklist: Checklist
    notify: list[User]
