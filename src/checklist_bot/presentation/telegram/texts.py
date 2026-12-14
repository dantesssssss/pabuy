"""Message texts. Messages use HTML parse mode: every user-provided string goes through
``html.quote``. Button labels are plain text and need no escaping."""

from aiogram import html

from checklist_bot.application.read_models import ChecklistSummary, ChecklistView
from checklist_bot.domain.entities import Checklist, User
from checklist_bot.domain.enums import ListType

TYPE_ICONS = {ListType.TODO: "📝", ListType.SHOPPING: "🛒"}
TYPE_LABELS = {ListType.TODO: "To-do", ListType.SHOPPING: "Shopping"}

OPEN_A_LIST_FIRST = "Open a list first with /lists, or create one with /newlist."

# Completed items are not capped, so only the most recent get buttons. With
# MAX_ACTIVE_ITEMS open items this keeps every keyboard under Telegram's ~100 buttons.
MAX_DONE_SHOWN = 20


def display_name(user: User) -> str:
    """How a user is named to other members (plain text; quote it for HTML)."""
    return f"@{user.username}" if user.username else user.first_name


def overview_text(summaries: list[ChecklistSummary]) -> str:
    if not summaries:
        return "You have no lists yet. Create your first one:"
    return "<b>Your lists</b>"


def choose_type_text() -> str:
    return "What kind of list?"


def ask_name_text(list_type: ListType) -> str:
    label = TYPE_LABELS[list_type].lower()
    return f"{TYPE_ICONS[list_type]} Send me a name for the new {label} list, or /cancel."


def checklist_text(view: ChecklistView, *, editing: bool, show_done: bool = False) -> str:
    checklist = view.checklist
    done, total = len(view.done_items), len(view.items)
    lines = [
        f"{TYPE_ICONS[checklist.list_type]} <b>{html.quote(checklist.name)}</b>",
        f"{done} of {total} done" if total else "No items yet.",
    ]
    if (show_done or editing) and done > MAX_DONE_SHOWN:
        lines.append(f"Showing the {MAX_DONE_SHOWN} most recently done.")
    if editing:
        hint = "Tap an item to remove it."
    else:
        hint = "Tap an item to tick it off. Send a message to add items, one per line."
    return "\n".join(lines) + f"\n\n<i>{hint}</i>"


def confirm_delete_text(checklist: Checklist) -> str:
    return f"Delete <b>{html.quote(checklist.name)}</b> and all its items? This cannot be undone."


def deleted_text(checklist: Checklist) -> str:
    return f"Deleted <b>{html.quote(checklist.name)}</b>."
