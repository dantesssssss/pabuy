from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from checklist_bot.domain.entities import Checklist, ListItem, ListMember
from checklist_bot.domain.entities.checklist import MAX_LIST_NAME_LENGTH
from checklist_bot.domain.entities.list_item import MAX_ITEM_TITLE_LENGTH
from checklist_bot.domain.enums import ListType, MemberRole
from checklist_bot.domain.exceptions import (
    InvalidItemTitleError,
    InvalidListNameError,
    PermissionDeniedError,
)

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
ANNA, BORIS = uuid4(), uuid4()


def make_list(name: str) -> Checklist:
    return Checklist.create(name=name, list_type=ListType.SHOPPING, owner_id=ANNA, now=NOW)


def make_item(title: str = "Milk") -> ListItem:
    return ListItem.create(list_id=uuid4(), title=title, position=1, now=NOW)


def test_list_name_whitespace_is_collapsed() -> None:
    assert make_list("  Weekly \n  groceries ").name == "Weekly groceries"


@pytest.mark.parametrize("name", ["", "   ", "\n\t"])
def test_blank_list_name_is_rejected(name: str) -> None:
    with pytest.raises(InvalidListNameError, match="empty"):
        make_list(name)


def test_list_name_length_is_limited() -> None:
    make_list("x" * MAX_LIST_NAME_LENGTH)
    with pytest.raises(InvalidListNameError, match=str(MAX_LIST_NAME_LENGTH)):
        make_list("x" * (MAX_LIST_NAME_LENGTH + 1))


def test_item_title_rules() -> None:
    assert make_item("  oat   milk ").title == "oat milk"
    with pytest.raises(InvalidItemTitleError, match="empty"):
        make_item("  ")
    with pytest.raises(InvalidItemTitleError, match=str(MAX_ITEM_TITLE_LENGTH)):
        make_item("x" * (MAX_ITEM_TITLE_LENGTH + 1))


def test_completing_records_who_and_when() -> None:
    item = make_item()

    assert item.set_completed(True, by=ANNA, at=NOW) is True
    assert (item.is_completed, item.completed_by, item.completed_at) == (True, ANNA, NOW)


def test_completing_twice_keeps_the_first_completer() -> None:
    item = make_item()
    item.set_completed(True, by=ANNA, at=NOW)

    changed = item.set_completed(True, by=BORIS, at=NOW + timedelta(seconds=1))

    assert changed is False
    assert (item.completed_by, item.completed_at) == (ANNA, NOW)


def test_reopening_clears_completion() -> None:
    item = make_item()
    item.set_completed(True, by=ANNA, at=NOW)

    assert item.set_completed(False, by=BORIS, at=NOW) is True
    assert (item.is_completed, item.completed_by, item.completed_at) == (False, None, None)


def test_only_the_owner_may_delete_a_list() -> None:
    list_id = uuid4()
    ListMember.owner(list_id=list_id, user_id=ANNA, now=NOW).ensure_can_delete_list()

    editor = ListMember(list_id=list_id, user_id=BORIS, role=MemberRole.EDITOR, joined_at=NOW)
    with pytest.raises(PermissionDeniedError):
        editor.ensure_can_delete_list()
