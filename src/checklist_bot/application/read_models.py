"""Read-only views returned by queries and services, shaped for display."""

from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

from checklist_bot.domain.entities import (
    Checklist,
    DealRun,
    ListItem,
    Offer,
    ThankYouPhrase,
    User,
)
from checklist_bot.domain.enums import ListType, MemberRole, Store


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
    # Whether this server has deal search; it is on for the list if it has deal stores.
    deal_search: bool = False
    # The cheapest offer running today for each open item that has one.
    deals: dict[UUID, Offer] = field(default_factory=dict)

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
class DealsView:
    """A shopping list's deals, for its Deals screen."""

    checklist: Checklist
    items: list[ListItem]  # the open ones, in list order
    # The matched offers that have not ended, running and upcoming, by item, cheapest first.
    offers: dict[UUID, list[Offer]]
    today: date  # in Poland, where the offers' dates are
    # Looking for new deals failed just now (the AI model was unreachable or busy): the
    # offers are those found before.
    check_failed: bool = False
    # The user asked for new matches too often today; the deals shown are from earlier.
    limit_reached: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class DealMessagesView:
    """Which of a shopping list's open items new-deal messages name, for its switches."""

    checklist: Checklist
    items: list[ListItem]  # the open ones, in list order
    muted: frozenset[UUID]  # those the messages leave out


@dataclass(frozen=True, slots=True, kw_only=True)
class DealNotice:
    """New deals for a list's open items, for one message to each of its members."""

    checklist: Checklist
    # The items with new deals, in list order, each with its new offers, cheapest first.
    deals: list[tuple[ListItem, list[Offer]]]
    today: date  # in Poland, where the offers' dates are
    notify: list[User]  # every member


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


@dataclass(frozen=True, slots=True, kw_only=True)
class Thanks:
    """A thank-you from the actor to ``recipient`` about a list they share.

    ``index`` is the phrase's number, which the button to send it carries: its position in
    the file, or ``APPROVED_PHRASES_FROM`` plus its position among the approved ones.
    ``text`` is the phrase, or the actor's own message (``index`` None).
    """

    checklist: Checklist
    recipient: User
    text: str
    index: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SettingsView:
    """What /settings offers the actor: suggesting thank-yous, and to the admin the number of
    suggestions waiting (``pending``, None for everyone else)."""

    can_suggest: bool
    pending: int | None = None

    @property
    def for_admin(self) -> bool:
        return self.pending is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class Suggestion:
    """A suggested thank-you and who suggested it. ``notify`` is the admin, to ask them to
    decide, or None: the admin's own suggestions are added at once, and an admin who never
    started the bot cannot be messaged."""

    phrase: ThankYouPhrase
    suggester: User
    notify: User | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class PhraseDecision:
    """The admin's decision on a suggestion, to tell its ``suggester``, and how many
    suggestions are still waiting."""

    phrase: ThankYouPhrase
    suggester: User
    pending: int


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageTotals:
    """How much the bot is used, for the admin's dashboard: counts only, never a name, a
    title or anything else people wrote. "Recently" is a window the caller chooses."""

    users: int
    users_joined_this_week: int
    users_active_today: int  # seen in the last 24 hours
    users_active_this_week: int
    lists: int
    shopping_lists: int
    shared_lists: int  # with more than one member
    lists_changed_this_week: int
    open_items: int
    completed_items: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelUsage:
    """Requests to the AI model in one quota day, by API key number (from 1, never the key
    itself), and when keys ran out of quota that day."""

    day: date
    requests: dict[int, int]
    used_up: dict[int, datetime]


@dataclass(frozen=True, slots=True, kw_only=True)
class StoreDeals:
    """A store's leaflets and offers that have not ended, and the lists that watch it."""

    store: Store
    leaflets: int
    offers: int
    lists: int


@dataclass(frozen=True, slots=True, kw_only=True)
class KeyUse:
    """One API key's use today: by the deals job, by the bot (matching on demand), and when
    it ran out, if it did."""

    number: int
    job_requests: int
    bot_requests: int
    used_up_at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class DealSearchView:
    """Deal search for the admin's dashboard. ``on`` is False without an API key."""

    on: bool
    runs: list[DealRun]  # the latest, newest first
    overdue: bool  # on, and no run has finished for over a day
    stores: list[StoreDeals]
    muted_items: int
    quota_day: date
    keys: list[KeyUse]


@dataclass(frozen=True, slots=True, kw_only=True)
class PhraseQueue:
    """Suggested thank-you phrases waiting for the admin: how many, and the oldest few.
    Without who suggested them."""

    waiting: int
    oldest: list[ThankYouPhrase]
