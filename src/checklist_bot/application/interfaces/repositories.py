"""Repository protocols. Implementations live in ``infrastructure.persistence.repositories``.

Repositories work with domain entities and read models only. They write within the
caller's transaction and never commit; services commit through ``UnitOfWork``.
"""

from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from checklist_bot.application.read_models import ChecklistSummary, StoreDeals, UsageTotals
from checklist_bot.domain.entities import (
    Checklist,
    DealRun,
    Invitation,
    Leaflet,
    ListItem,
    ListMember,
    Offer,
    ThankYouPhrase,
    User,
)
from checklist_bot.domain.enums import Store


class UserRepository(Protocol):
    async def get_by_telegram_id(self, telegram_id: int) -> User | None: ...

    async def get_many(self, user_ids: Sequence[UUID]) -> list[User]: ...

    async def add(self, user: User) -> None: ...

    async def update(self, user: User) -> None:
        """Persist changes to an existing user's profile fields."""
        ...


class ChecklistRepository(Protocol):
    """Lists and their memberships."""

    async def add(self, checklist: Checklist, owner: ListMember) -> None: ...

    async def get(self, list_id: UUID) -> Checklist | None:
        """The list as stored now, never a copy read earlier in the transaction."""
        ...

    async def lock(self, list_id: UUID) -> None:
        """Hold back other writers to this list until the transaction ends.

        Call it before reading what a change depends on (a count checked against a cap, the
        next position, an item's state) when another member may change the same list at the
        same moment. Afterwards, commit or raise: the lock is held until then.
        """
        ...

    async def update(self, checklist: Checklist) -> None:  # name, deal stores, updated_at
        """Persist the list's name and ``updated_at``."""
        ...

    async def get_member(self, list_id: UUID, user_id: UUID) -> ListMember | None:
        """The membership as stored now: checks repeated under the lock must see removals."""
        ...

    async def members(self, list_id: UUID) -> list[ListMember]:
        """The list's members: the owner first, then in joining order."""
        ...

    async def add_member(self, member: ListMember) -> None: ...

    async def remove_member(self, list_id: UUID, user_id: UUID) -> None: ...

    async def summaries_for_user(self, user_id: UUID) -> list[ChecklistSummary]:
        """Lists the user belongs to, most recently changed first."""
        ...

    async def touch(self, list_id: UUID, now: datetime) -> None:
        """Record that the list or one of its items changed."""
        ...

    async def delete(self, list_id: UUID) -> None:
        """Delete the list together with its members and items."""
        ...


class ItemRepository(Protocol):
    async def add_many(self, items: Sequence[ListItem]) -> None: ...

    async def get(self, item_id: UUID) -> ListItem | None:
        """The item as stored now, never a copy read earlier in the transaction."""
        ...

    async def for_list(self, list_id: UUID) -> list[ListItem]:
        """All items of a list, ordered by position."""
        ...

    async def count_active(self, list_id: UUID) -> int: ...

    async def max_position(self, list_id: UUID) -> int:
        """The highest position in the list, or 0 if it has no items."""
        ...

    async def update(self, item: ListItem) -> None:
        """Persist changes to an item's completion state."""
        ...

    async def delete(self, item_id: UUID) -> None: ...

    async def delete_completed(self, list_id: UUID) -> int:
        """Delete the list's completed items and return how many were deleted."""
        ...


class InvitationRepository(Protocol):
    async def add(self, invitation: Invitation) -> None: ...

    async def get_by_token_hash(self, token_hash: str) -> Invitation | None: ...

    async def mark_accepted(self, invitation: Invitation) -> bool:
        """Save the acceptance unless the invitation was already accepted.

        Returns False if someone else accepted it first, so one link admits one person even
        when two people tap Join at the same moment.
        """
        ...


class ThankYouPhraseRepository(Protocol):
    async def add(self, phrase: ThankYouPhrase) -> bool:
        """Save a new suggestion, unless a phrase with its ``text_key`` exists, whatever came
        of it. Returns False then, even if someone else saved it a moment ago."""
        ...

    async def get(self, phrase_id: UUID) -> ThankYouPhrase | None: ...

    async def decide(self, phrase: ThankYouPhrase) -> bool:
        """Save the decision (status, decided_at) if the phrase is still pending. Returns
        False if it was decided meanwhile: two decisions at once (a double tap, or Telegram
        and the dashboard) save only the first."""
        ...

    async def approved_texts(self) -> list[str]:
        """Approved phrases in the order they were approved: a new one only adds at the
        end, so a phrase's position stays the same."""
        ...

    async def pending_count(self, suggested_by: UUID | None = None) -> int:
        """Suggestions waiting for the admin: one user's, or everyone's."""
        ...

    async def oldest_pending(self) -> ThankYouPhrase | None: ...


class DealRepository(Protocol):
    """Imported leaflets and their offers."""

    async def leaflets_of(self, store: Store) -> dict[str, Leaflet]:
        """The store's saved leaflets, finished or not, by source ID."""
        ...

    async def offers_of(self, leaflet_id: UUID) -> list[Offer]: ...

    async def add_run(self, run: DealRun) -> None:
        """Save what a run of the deals job did, for the admin's dashboard."""
        ...

    async def delete_runs_before(self, at: datetime) -> None:
        """Forget runs that started before ``at``."""
        ...

    async def save_leaflet(self, leaflet: Leaflet, offers: Sequence[Offer]) -> None:
        """Add the leaflet, or save how far it has been read, together with new offers.

        The offers count as saved at the leaflet's ``updated_at``: new-deal messages are
        about offers saved after a list's members were last told.
        """
        ...

    async def delete_expired(self, *, before: date) -> int:
        """Delete leaflets that ended before ``before`` and have no offer still running.

        Their offers go with them. Returns how many leaflets were deleted.
        """
        ...

    async def current_offers(self, stores: Collection[Store], *, today: date) -> list[Offer]:
        """The stores' offers that have not ended by ``today``: running and upcoming."""
        ...

    async def matched_offers(self, list_id: UUID, *, today: date) -> dict[UUID, list[Offer]]:
        """The offers matched with the list's items that have not ended, by item ID, cheapest
        first."""
        ...

    async def replace_matches(
        self, list_id: UUID, matches: Mapping[UUID, Sequence[UUID]], *, matched_at: datetime
    ) -> None:
        """Make ``matches`` (item ID to offer IDs) the list's matches, as of ``matched_at``.

        Items and offers deleted meanwhile are left out.
        """
        ...

    async def forget_matches(self, list_id: UUID) -> None:
        """Drop the list's matches and mark it as never matched (its stores changed)."""
        ...

    async def needs_matching(self, list_id: UUID) -> bool:
        """Whether the list watches stores and was not matched since it was set up, since an
        open item changed, or since one of its stores' leaflets got offers."""
        ...

    async def lists_needing_matching(self) -> list[UUID]:
        """Every list for which ``needs_matching`` holds."""
        ...

    async def lists_to_tell(self) -> list[UUID]:
        """Lists whose members can be told about new deals: they watch stores and have been
        matched, whether due again or not."""
        ...

    async def matched_at(self, list_id: UUID) -> datetime | None:
        """When the list's last match read its items; None if it is not matched."""
        ...

    async def new_deals(self, list_id: UUID, *, today: date) -> dict[UUID, list[Offer]]:
        """Like ``matched_offers``, only offers saved after the list's members were last
        told about their store's offers (``set_notified_at``)."""
        ...

    async def set_notified_at(
        self, list_id: UUID, at: datetime, *, stores: Collection[Store] | None = None
    ) -> None:
        """The list's members know of the deals in offers saved up to ``at`` by ``stores``
        (by default every store the list watches). It never moves a store's time back."""
        ...

    async def search_words(self, item_ids: Collection[UUID]) -> dict[UUID, list[str]]:
        """The items' saved search words, by item ID. Items never asked about are left out."""
        ...

    async def muted_items(self, list_id: UUID) -> set[UUID]:
        """The list's items its members get no new-deal messages about."""
        ...

    async def set_muted(self, item_id: UUID, muted: bool, *, at: datetime) -> bool:
        """Mute or unmute new-deal messages about an item; False if it already was so."""
        ...

    async def save_search_words(self, words: Mapping[UUID, Sequence[str]]) -> None:
        """Save items' search words, replacing any they had. Items deleted meanwhile are
        skipped. They go when their item does."""
        ...


class DashboardRepository(Protocol):
    """Totals across the whole bot, for the admin's dashboard. Counts only."""

    async def usage_totals(self, *, day_ago: datetime, week_ago: datetime) -> UsageTotals:
        """Users, lists and items. "Today" counts from ``day_ago``, "this week" from
        ``week_ago``; users never seen since ``last_seen_at`` was added are not active."""
        ...

    async def recent_runs(self, limit: int) -> list[DealRun]:
        """The deals job's latest runs, newest first."""
        ...

    async def runs_on_quota_day(self, day: date) -> list[DealRun]:
        """The runs whose model requests count in quota day ``day``."""
        ...

    async def store_deals(self, today: date) -> list[StoreDeals]:
        """Every store, in ``Store`` order: its leaflets and offers not ended by ``today``,
        and the lists that watch it."""
        ...

    async def muted_item_count(self) -> int:
        """Items whose new-deal messages members turned off."""
        ...

    async def pending_phrases(self, limit: int) -> list[ThankYouPhrase]:
        """Suggested thank-you phrases waiting for the admin, the oldest first."""
        ...

    async def pending_phrase_count(self) -> int: ...
