"""ListItem: one entry in a list."""

from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID, uuid4

from checklist_bot.domain.entities.text import normalize_text
from checklist_bot.domain.exceptions import InvalidItemTitleError

MAX_ITEM_TITLE_LENGTH = 200


@dataclass(slots=True, kw_only=True)
class ListItem:
    id: UUID
    list_id: UUID
    title: str
    # Display order within the list; new items go to the end.
    position: int
    is_completed: bool
    completed_by: UUID | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def create(cls, *, list_id: UUID, title: str, position: int, now: datetime) -> Self:
        return cls(
            id=uuid4(),
            list_id=list_id,
            title=validate_item_title(title),
            position=position,
            is_completed=False,
            completed_by=None,
            completed_at=None,
            created_at=now,
            updated_at=now,
        )

    def set_completed(self, completed: bool, *, by: UUID, at: datetime) -> bool:
        """Move the item to the requested state. Returns whether anything changed.

        Setting a state rather than toggling makes repeated requests harmless: a double tap,
        or two members ticking the same item, leaves it ticked once, credited to the first.
        """
        if completed == self.is_completed:
            return False
        self.is_completed = completed
        self.completed_by = by if completed else None
        self.completed_at = at if completed else None
        self.updated_at = at
        return True


def validate_item_title(title: str) -> str:
    """Return the normalised title, or raise ``InvalidItemTitleError``."""
    normalized = normalize_text(title)
    if not normalized:
        raise InvalidItemTitleError("An item cannot be empty.")
    if len(normalized) > MAX_ITEM_TITLE_LENGTH:
        raise InvalidItemTitleError(
            f"An item can be at most {MAX_ITEM_TITLE_LENGTH} characters long."
        )
    return normalized
