"""Checklist: a named to-do or shopping list (table ``lists``)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Self
from uuid import UUID, uuid4

from checklist_bot.domain.entities.text import normalize_text
from checklist_bot.domain.enums import ListType
from checklist_bot.domain.exceptions import InvalidListNameError

MAX_LIST_NAME_LENGTH = 100

# Every open item and every list in the overview is one keyboard button, and Telegram
# rejects keyboards of more than about 100 buttons.
MAX_ACTIVE_ITEMS = 50
MAX_LISTS_PER_USER = 30
MAX_MEMBERS_PER_LIST = 10


@dataclass(slots=True, kw_only=True)
class Checklist:
    id: UUID
    name: str
    list_type: ListType
    owner_id: UUID
    created_at: datetime
    updated_at: datetime

    @classmethod
    def create(cls, *, name: str, list_type: ListType, owner_id: UUID, now: datetime) -> Self:
        return cls(
            id=uuid4(),
            name=validate_list_name(name),
            list_type=list_type,
            owner_id=owner_id,
            created_at=now,
            updated_at=now,
        )

    def rename(self, name: str, *, now: datetime) -> bool:
        """Rename the list. Returns False if the normalised name is unchanged."""
        new_name = validate_list_name(name)
        if new_name == self.name:
            return False
        self.name = new_name
        self.updated_at = now
        return True


def validate_list_name(name: str) -> str:
    """Return the normalised name, or raise ``InvalidListNameError``."""
    normalized = normalize_text(name)
    if not normalized:
        raise InvalidListNameError("A list name cannot be empty.")
    if len(normalized) > MAX_LIST_NAME_LENGTH:
        raise InvalidListNameError(
            f"A list name can be at most {MAX_LIST_NAME_LENGTH} characters long."
        )
    return normalized
