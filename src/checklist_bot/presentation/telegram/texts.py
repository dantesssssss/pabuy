"""Message texts. Messages use HTML parse mode: every user-provided string goes through
``html.quote``. Button labels are plain text and need no escaping."""

from collections.abc import Sequence

from aiogram import html

from checklist_bot.application.read_models import (
    ChecklistSummary,
    ChecklistView,
    InvitationPreview,
    MembersView,
)
from checklist_bot.domain.entities import MAX_MEMBERS_PER_LIST, Checklist, ListItem, User
from checklist_bot.domain.entities.invitation import INVITATION_LIFETIME
from checklist_bot.domain.enums import ListType, MemberRole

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


def rename_prompt_text(checklist: Checklist) -> str:
    return f"🏷 Send a new name for <b>{html.quote(checklist.name)}</b>, or /cancel."


# --- Members and invitations ---

_LINK_LIFETIME = f"{int(INVITATION_LIFETIME.total_seconds() // 3600)} hours"


def _name(user: User) -> str:
    return html.quote(display_name(user))


def _list(checklist: Checklist) -> str:
    return f"<b>{html.quote(checklist.name)}</b>"


def members_text(view: MembersView) -> str:
    lines = [f"👥 {_list(view.checklist)}"]
    for entry in view.members:
        if entry.role is MemberRole.OWNER:
            lines.append(f"👑 {_name(entry.user)}, owner")
        else:
            lines.append(f"• {_name(entry.user)}")
    if view.role is not MemberRole.OWNER:
        hint = "Only the owner can invite people."
    elif len(view.members) >= MAX_MEMBERS_PER_LIST:
        hint = f"A list can have at most {MAX_MEMBERS_PER_LIST} members."
    else:
        hint = f"Invite someone with a link. It works once and expires in {_LINK_LIFETIME}."
    return "\n".join(lines) + f"\n\n<i>{hint}</i>"


def invite_link_text(checklist: Checklist, link: str) -> str:
    return (
        f"🔗 Forward this link to the person you want to share {_list(checklist)} with. "
        f"It works once and expires in {_LINK_LIFETIME}.\n\n{link}"
    )


def invitation_text(preview: InvitationPreview) -> str:
    label = TYPE_LABELS[preview.checklist.list_type].lower()
    return (
        f"📨 <b>{_name(preview.inviter)}</b> invites you to the {label} list "
        f"{_list(preview.checklist)}."
    )


def already_member_text(checklist: Checklist) -> str:
    return f"You are already a member of {_list(checklist)}."


DECLINED_TEXT = "No problem, you did not join."


def confirm_remove_text(user: User, checklist: Checklist) -> str:
    return (
        f"Remove {_name(user)} from {_list(checklist)}? They will need a new invitation to rejoin."
    )


def confirm_leave_text(checklist: Checklist) -> str:
    return f"Leave {_list(checklist)}? You will need a new invitation to rejoin."


def left_text(checklist: Checklist) -> str:
    return f"You left {_list(checklist)}."


# Notices to the other people a change affects.


def joined_notice(user: User, checklist: Checklist) -> str:
    return f"👥 {_name(user)} joined {_list(checklist)}."


def left_notice(user: User, checklist: Checklist) -> str:
    return f"👥 {_name(user)} left {_list(checklist)}."


def removed_notice(by: User, checklist: Checklist) -> str:
    return f"👥 {_name(by)} removed you from {_list(checklist)}."


def deleted_notice(by: User, checklist: Checklist) -> str:
    return f"🗑 {_name(by)} deleted the list {_list(checklist)}."


# What other members are told about changes to items and names (digests.py).

MAX_TITLES_PER_LINE = 5
MAX_TITLE_SHOWN = 60


def _title(title: str) -> str:
    """An item title or list name, escaped and cut short enough for a notice line."""
    if len(title) > MAX_TITLE_SHOWN:
        title = f"{title[: MAX_TITLE_SHOWN - 1]}…"
    return html.quote(title)


def added_line(items: Sequence[ListItem]) -> str:
    titles = ", ".join(_title(item.title) for item in items[:MAX_TITLES_PER_LINE])
    more = len(items) - MAX_TITLES_PER_LINE
    return f"➕ added {titles}" + (f" and {more} more" if more > 0 else "")


def completion_line(item: ListItem) -> str:
    if item.is_completed:
        return f"☑ ticked off {_title(item.title)}"
    return f"☐ unticked {_title(item.title)}"


def removed_line(item: ListItem) -> str:
    return f"❌ removed {_title(item.title)}"


def cleared_line(count: int) -> str:
    return f"🧹 cleared {count} completed item{'' if count == 1 else 's'}"


def renamed_line(previous_name: str) -> str:
    return f"🏷 renamed it from {_title(previous_name)}"


def digest_text(checklist: Checklist, author: User, lines: Sequence[str]) -> str:
    changes = "\n".join(lines)
    return (
        f"✏️ {_name(author)} changed {TYPE_ICONS[checklist.list_type]} {_list(checklist)}:\n"
        f"{changes}\n\nSee the whole list with /lists."
    )
