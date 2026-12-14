from datetime import UTC, datetime, timedelta
from uuid import uuid4

from checklist_bot.application.read_models import ChecklistView
from checklist_bot.domain.entities import MAX_ACTIVE_ITEMS, Checklist, ListItem
from checklist_bot.domain.enums import ListType, MemberRole
from checklist_bot.presentation.telegram.keyboards.checklists import checklist_keyboard
from checklist_bot.presentation.telegram.texts import MAX_DONE_SHOWN, checklist_text

START = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
# Telegram does not document a limit, but rejects keyboards of more than about 100 buttons.
TELEGRAM_BUTTON_LIMIT = 100


def full_list_with_history(done_count: int) -> ChecklistView:
    """A list at the open-item cap, plus ``done_count`` items completed one minute apart."""
    owner = uuid4()
    checklist = Checklist.create(
        name="Groceries", list_type=ListType.SHOPPING, owner_id=owner, now=START
    )
    items = [
        ListItem.create(list_id=checklist.id, title=f"item {n}", position=n, now=START)
        for n in range(MAX_ACTIVE_ITEMS + done_count)
    ]
    for n, item in enumerate(items[MAX_ACTIVE_ITEMS:]):
        item.set_completed(True, by=owner, at=START + timedelta(minutes=n))
    return ChecklistView(checklist=checklist, role=MemberRole.OWNER, items=items, members={})


def labels(view: ChecklistView, *, show_done: bool, editing: bool) -> list[str]:
    markup = checklist_keyboard(view, show_done=show_done, editing=editing)
    return [button.text for row in markup.inline_keyboard for button in row]


def test_done_and_edit_views_stay_under_the_button_limit() -> None:
    """Regression: completed items are not capped, so every one used to get a button."""
    view = full_list_with_history(done_count=200)
    newest_done, oldest_done = f"item {MAX_ACTIVE_ITEMS + 199}", f"item {MAX_ACTIVE_ITEMS}"

    show_done = labels(view, show_done=True, editing=False)
    editing = labels(view, show_done=False, editing=True)

    for keyboard in (show_done, editing):
        assert len(keyboard) < TELEGRAM_BUTTON_LIMIT
    assert len([label for label in show_done if label.startswith("☑")]) == MAX_DONE_SHOWN
    assert f"☑ {newest_done}" in show_done
    assert f"☑ {oldest_done}" not in show_done
    assert {"🧹 Clear done", "⬅️ Lists"} <= set(show_done)
    assert {f"❌ {newest_done}", "🗑 Delete list", "✔️ Done"} <= set(editing)
    assert f"Showing the {MAX_DONE_SHOWN} most recently done" in checklist_text(
        view, editing=False, show_done=True
    )
