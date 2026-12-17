"""Message texts. Messages use HTML parse mode: every user-provided string goes through
``html.quote``. Button labels are plain text and need no escaping."""

from collections.abc import Collection, Sequence
from datetime import date

from aiogram import html

from checklist_bot.application.read_models import (
    ChecklistSummary,
    ChecklistView,
    DealMessagesView,
    DealNotice,
    DealsView,
    InvitationPreview,
    MembersView,
    PhraseDecision,
    SettingsView,
    Suggestion,
    Thanks,
)
from checklist_bot.domain.entities import (
    MAX_MEMBERS_PER_LIST,
    Checklist,
    ListItem,
    Offer,
    ThankYouPhrase,
    User,
)
from checklist_bot.domain.entities.invitation import INVITATION_LIFETIME
from checklist_bot.domain.entities.thank_you_phrase import MAX_PHRASE_LENGTH
from checklist_bot.domain.enums import ListType, MemberRole, PhraseStatus, Store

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


# --- Thanking whoever ticked items off ---

THANKS_CANCELLED = "Cancelled. Nothing was sent."


def thanks_text(sender: User, thanks: Thanks) -> str:
    """What the person thanked gets: a thank-you phrase, or the sender's own message."""
    about = f"{TYPE_ICONS[thanks.checklist.list_type]} {_list(thanks.checklist)}"
    if thanks.index is None:
        return f"💬 {_name(sender)} about {about}:\n{html.quote(thanks.text)}"
    return f"💛 {_name(sender)} thanks you for {about}:\n{html.quote(thanks.text)}"


def thanks_preview_text(sender: User, thanks: Thanks) -> str:
    """The thank-you shown before sending: exactly what the other person will get."""
    return (
        f"{_name(thanks.recipient)} will get:\n"
        f"<blockquote>{thanks_text(sender, thanks)}</blockquote>"
    )


def thanks_sent_text(sender: User, thanks: Thanks) -> str:
    return (
        f"✅ Sent to {_name(thanks.recipient)}:\n"
        f"<blockquote>{thanks_text(sender, thanks)}</blockquote>"
    )


def write_thanks_prompt(checklist: Checklist, recipient: User) -> str:
    return (
        f"✍️ Write your message to {_name(recipient)} about "
        f"{TYPE_ICONS[checklist.list_type]} {_list(checklist)}. Send /cancel to stop."
    )


def already_thanked_alert(recipient: User) -> str:
    """For a button tap's alert, which is plain text, not HTML."""
    return f"You already thanked {display_name(recipient)} for these changes."


def already_thanked_text(recipient: User) -> str:
    return f"You already thanked {_name(recipient)} for these changes."


def unreachable_alert(recipient: User) -> str:
    """For a button tap's alert, which is plain text, not HTML."""
    return f"Couldn't reach {display_name(recipient)}: they may have blocked the bot."


def unreachable_text(recipient: User) -> str:
    return f"Couldn't reach {_name(recipient)}: they may have blocked the bot."


# --- Settings, and thank-you phrases users suggest ---

SUGGESTION_CANCELLED = "Cancelled. Nothing was suggested."
NO_SUGGESTIONS_WAITING = "No suggestions are waiting."


def settings_text(view: SettingsView) -> str:
    if not view.can_suggest:
        return "<b>⚙️ Settings</b>\n\nThere is nothing to set yet."
    lines = [
        "<b>⚙️ Settings</b>",
        "",
        "💛 Suggest a thank-you in a language of your choice: once approved, it may be "
        "picked when someone taps 🙏 Thank you.",
    ]
    if view.pending:
        lines.append(f"📋 {_suggestions(view.pending)} waiting for you.")
    return "\n".join(lines)


def suggest_prompt() -> str:
    return (
        "💛 Send a thank-you as it should read, in any language, for example "
        f"<i>Merci !</i> At most {MAX_PHRASE_LENGTH} characters. Send /cancel to stop."
    )


def suggested_text(suggestion: Suggestion) -> str:
    """The reply to a suggestion: the admin's own is added at once."""
    if suggestion.phrase.status is PhraseStatus.APPROVED:
        return f"💛 Added {_phrase(suggestion.phrase)}: it may be picked from now on."
    return f"💛 Thanks! {_phrase(suggestion.phrase)} will be added once it is approved."


def suggestion_text(suggestion: Suggestion) -> str:
    """To the admin, with buttons to add or reject it."""
    return (
        f"💡 {_name(suggestion.suggester)} suggests a thank-you:\n"
        f"<blockquote>{html.quote(suggestion.phrase.text)}</blockquote>"
    )


def decision_text(decision: PhraseDecision) -> str:
    """To the admin, in place of the suggestion they decided on."""
    outcome = "✅ Added" if decision.phrase.status is PhraseStatus.APPROVED else "❌ Rejected"
    text = (
        f"{outcome}, from {_name(decision.suggester)}:\n"
        f"<blockquote>{html.quote(decision.phrase.text)}</blockquote>"
    )
    if decision.pending:
        text += f"\n\n📋 {_suggestions(decision.pending)} waiting."
    return text


def decided_text(phrase: ThankYouPhrase) -> str:
    """To whoever suggested the phrase."""
    if phrase.status is PhraseStatus.APPROVED:
        return (
            f"💛 Your thank-you {_phrase(phrase)} was added: it may now be picked when "
            "someone taps 🙏 Thank you."
        )
    return f"Your thank-you {_phrase(phrase)} was not added."


def _phrase(phrase: ThankYouPhrase) -> str:
    return f"«{html.quote(phrase.text)}»"


def _suggestions(count: int) -> str:
    return f"{count} suggestion" if count == 1 else f"{count} suggestions"


def deal_stores_line(stores: Collection[Store]) -> str:
    if not stores:
        return "🏷 turned deal search off"
    return f"🏷 now looks for deals at {store_names(stores)}"


def deal_messages_line(item_title: str, *, on: bool) -> str:
    if on:
        return f"🔔 turned deal messages for {_title(item_title)} back on"
    return f"🔕 turned off deal messages for {_title(item_title)}"


# --- Deal search ---

STORE_NAMES = {
    Store.LIDL: "Lidl",
    Store.BIEDRONKA: "Biedronka",
    Store.AUCHAN: "Auchan",
    Store.ROSSMANN: "Rossmann",
    Store.HEBE: "Hebe",
}
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# Offers per item on the Deals screen; the rest are counted.
MAX_OFFERS_SHOWN = 3
MAX_PRODUCT_SHOWN = 80
# Below Telegram's 4096 characters, leaving room for the closing lines.
MAX_DEALS_TEXT = 3600
LOOKING_FOR_DEALS = "🔎 Looking for deals…"


def store_names(stores: Collection[Store]) -> str:
    """The stores in a fixed order, e.g. "Lidl, Biedronka" (plain text)."""
    return ", ".join(STORE_NAMES[store] for store in Store if store in stores)


def price_text(grosze: int) -> str:
    return f"{grosze // 100},{grosze % 100:02d} zł"


def deal_mark(offer: Offer) -> str:
    """An offer in a few characters, for an item's button: its price, or its promotion."""
    if offer.price_grosze is not None:
        return price_text(offer.price_grosze)
    return (offer.promo or "")[:20]


def stores_text(checklist: Checklist) -> str:
    return (
        f"🏷 <b>Deal search</b> for {TYPE_ICONS[checklist.list_type]} {_list(checklist)}\n"
        "Pick the stores you shop at. Every morning their new leaflets are read, items on "
        "offer get a 🏷 with the price, and the list's members get a message about new "
        "deals.\n\n"
        "<i>To find the offers, the names of this list's items are sent to Google Gemini.</i>"
    )


def deal_messages_text(view: DealMessagesView) -> str:
    checklist = view.checklist
    head = f"🔔 <b>Deal messages</b> for {TYPE_ICONS[checklist.list_type]} {_list(checklist)}\n"
    if not view.items:
        return head + "The list has no open items."
    return head + (
        "New-deals messages name the items marked 🔔. Tap an item to turn its messages off "
        "(🔕) or back on, for everyone on the list. It keeps its 🏷 price and its offers on "
        "the Deals screen."
    )


def looking_for_deals_text() -> str:
    return f"{LOOKING_FOR_DEALS}\n<i>This takes a few seconds.</i>"


def deals_text(view: DealsView) -> str:
    checklist = view.checklist
    lines = [f"🏷 <b>Deals</b> for {TYPE_ICONS[checklist.list_type]} {_list(checklist)}"]
    if not checklist.deal_stores:
        return lines[0] + "\n\nDeal search is off. Pick stores to turn it on."
    lines.append(f"At {store_names(checklist.deal_stores)}")
    if view.limit_reached:
        lines.append(
            "\n<i>You have looked for new deals often today, the most there is. These were "
            "found earlier; the list is checked again tomorrow morning.</i>"
        )
    if view.check_failed:
        found_before = " These were found earlier." if view.offers else ""
        lines.append(
            "\n<i>Couldn't look for new deals just now. Try again in a few minutes."
            f"{found_before}</i>"
        )

    if not view.items:
        return "\n".join([*lines, "", "No open items to find deals for."])
    if not view.offers:
        if view.check_failed or view.limit_reached:
            return "\n".join(lines)
        return "\n".join([*lines, "", "No deals for this list's items in the current leaflets."])

    sections = [
        _deals_section(item, view.offers[item.id], view.today)
        for item in view.items
        if item.id in view.offers
    ]
    body: list[str] = []
    length = sum(len(line) + 1 for line in lines)
    for shown, section in enumerate(sections):
        if length + len(section) > MAX_DEALS_TEXT:
            body.append(f"…and deals for {len(sections) - shown} more items.")
            break
        body.append(section)
        length += len(section) + 2
    without = [item for item in view.items if item.id not in view.offers]
    if without and length < MAX_DEALS_TEXT:
        names = ", ".join(_title(item.title) for item in without[:MAX_TITLES_PER_LINE])
        more = len(without) - MAX_TITLES_PER_LINE
        body.append(
            f"<i>No deals for {names}" + (f" and {more} more" if more > 0 else "") + ".</i>"
        )
    return "\n".join(lines) + "\n\n" + "\n\n".join(body)


# Items named in a new-deals message; the rest are counted.
MAX_NOTICE_ITEMS = 10


def new_deals_text(notice: DealNotice) -> str:
    """One line per item with new deals: its cheapest new offer, and how many more."""
    checklist = notice.checklist
    head = f"🏷 New deals for {TYPE_ICONS[checklist.list_type]} {_list(checklist)}\n"
    lines: list[str] = []
    length = len(head)
    for shown, (item, offers) in enumerate(notice.deals):
        more = f" (and {len(offers) - 1} more)" if len(offers) > 1 else ""
        line = f"<b>{_title(item.title)}</b> · {_offer_line(offers[0], notice.today)}{more}"
        if shown == MAX_NOTICE_ITEMS or length + len(line) > MAX_DEALS_TEXT:
            lines.append(f"…and new deals for {len(notice.deals) - shown} more items.")
            break
        lines.append(line)
        length += len(line) + 1
    return head + "\n".join(lines)


def _deals_section(item: ListItem, offers: Sequence[Offer], today: date) -> str:
    lines = [f"<b>{_title(item.title)}</b>"]
    lines.extend(f"• {_offer_line(offer, today)}" for offer in offers[:MAX_OFFERS_SHOWN])
    if len(offers) > MAX_OFFERS_SHOWN:
        lines.append(f"  and {len(offers) - MAX_OFFERS_SHOWN} more")
    return "\n".join(lines)


def _offer_line(offer: Offer, today: date) -> str:
    """E.g. "Lidl: Mleko 1 l — <b>2,99 zł</b> (was 3,79 zł), z Lidl Plus, until Sat 20.12"."""
    product = offer.product
    if len(product) > MAX_PRODUCT_SHOWN:
        product = f"{product[: MAX_PRODUCT_SHOWN - 1]}…"
    details: list[str] = []
    if offer.price_grosze is not None:
        price = f"<b>{price_text(offer.price_grosze)}</b>"
        regular = offer.regular_price_grosze
        if regular is not None and regular > offer.price_grosze:
            price += f" (was {price_text(regular)})"
        details.append(price)
    if offer.promo:
        details.append(html.quote(offer.promo) if details else f"<b>{html.quote(offer.promo)}</b>")
    if offer.conditions:
        details.append(html.quote(offer.conditions))
    if offer.valid_from > today:
        details.append(f"from {_day(offer.valid_from)} to {_day(offer.valid_until)}")
    else:
        details.append(f"until {_day(offer.valid_until)}")
    return f"{STORE_NAMES[offer.store]}: {html.quote(product)} — {', '.join(details)}"


def _day(day: date) -> str:
    return f"{_WEEKDAYS[day.weekday()]} {day:%d.%m}"
