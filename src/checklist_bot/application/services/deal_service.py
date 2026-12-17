"""Deal search on shopping lists: choosing stores, and matching items with offers.

Matching asks an AI model (``ItemMatcher``), which takes seconds, but never with every
offer: the model names search words for each item once (saved with the item), our own
``OfferSearch`` finds a few candidate offers with them, and the model then picks among
those. The items are read under the list's lock, and the lock is released before the model
is asked; its answer is saved afterwards under the lock again, and only if the list still
watches the same stores. The time the items were read is saved with it. Every item change
takes the lock before its timestamp, so a change the read missed is stamped later and makes
the list due again.
"""

import logging
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import date, timedelta
from uuid import UUID

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.deals import (
    ExtractionError,
    ItemMatcher,
    ModelBusyError,
    QuotaExhaustedError,
)
from checklist_bot.application.interfaces.repositories import (
    ChecklistRepository,
    DealRepository,
    ItemRepository,
    UserRepository,
)
from checklist_bot.application.interfaces.unit_of_work import UnitOfWork
from checklist_bot.application.read_models import (
    DealMessagesView,
    DealNotice,
    DealsView,
    ListChange,
)
from checklist_bot.application.services.access import other_members, require_membership
from checklist_bot.domain.entities import Checklist, DealRun, ListItem, Offer, User
from checklist_bot.domain.entities.deals import (
    OfferSearch,
    cheapest_first,
    fold,
    store_date,
)
from checklist_bot.domain.enums import ListType, Store
from checklist_bot.domain.exceptions import (
    DealsNotAvailableError,
    ItemNotFoundError,
    ListNotFoundError,
)

logger = logging.getLogger(__name__)

# Runs of the deals job the admin's dashboard can show.
RUNS_KEPT = timedelta(days=30)
# Offers kept per item, of those running today and of those starting later each: "milk"
# can match dozens; the Deals screen shows three.
MAX_MATCHES_PER_ITEM = 8
# Candidate offers the model may pick from per item, of those running today and of those
# starting later, so that next week's deal is never crowded out by today's. A search word
# finding more is too broad ("ser" finds "Serek" too); the more specific words' finds and the
# cheapest are kept.
MAX_RUNNING_CANDIDATES = 60
MAX_LATER_CANDIDATES = 30
# Matches one user may ask for from the bot per day. Every one costs Gemini requests from
# the server's free-tier quota, which the morning import needs too; the morning run matches
# changed lists anyway.
MAX_MATCHES_PER_USER_PER_DAY = 20


class MatchBudget:
    """How many matches each user has asked for from the bot today. Lives as long as the
    dispatcher; a restart forgets it, which costs at most one more day's allowance."""

    def __init__(self, per_day: int = MAX_MATCHES_PER_USER_PER_DAY) -> None:
        self._per_day = per_day
        self._day: date | None = None
        self._used: dict[UUID, int] = {}

    def left(self, user_id: UUID, day: date) -> bool:
        return self._used.get(user_id, 0) < self._per_day if day == self._day else True

    def take(self, user_id: UUID, day: date) -> bool:
        """Count one match for the user, if they have one left today."""
        if day != self._day:
            self._day, self._used = day, {}
        if not self.left(user_id, day):
            return False
        self._used[user_id] = self._used.get(user_id, 0) + 1
        return True


@dataclass(kw_only=True)
class MatchReport:
    matched: int = 0
    failures: list[str] = field(default_factory=list)
    # Lists left due because the model was too busy: matched on a later run or tap.
    postponed: int = 0
    quota_exhausted: bool = False


class DealService:
    def __init__(
        self,
        checklists: ChecklistRepository,
        items: ItemRepository,
        deals: DealRepository,
        users: UserRepository,
        uow: UnitOfWork,
        *,
        matcher: ItemMatcher,
        clock: Clock = utc_now,
        budget: MatchBudget | None = None,
    ) -> None:
        """``budget``: how often users may have lists matched; None for the daily job."""
        self._checklists = checklists
        self._items = items
        self._deals = deals
        self._users = users
        self._uow = uow
        self._matcher = matcher
        self._clock = clock
        self._budget = budget

    async def deal_list(self, *, actor: User, list_id: UUID) -> Checklist:
        """The list with its deal stores, if ``actor`` is a member. Shopping lists only."""
        checklist, _ = await require_membership(self._checklists, actor, list_id)
        if checklist.list_type is not ListType.SHOPPING:
            raise DealsNotAvailableError
        return checklist

    async def set_store(
        self, *, actor: User, list_id: UUID, store: Store, watch: bool
    ) -> ListChange:
        """Start or stop looking for deals at one store. Any member may."""
        # Under the lock, so that two members choosing stores at once both count.
        await self._checklists.lock(list_id)
        checklist = await self.deal_list(actor=actor, list_id=list_id)
        stores = checklist.deal_stores | {store} if watch else checklist.deal_stores - {store}
        return await self._save_stores(actor, checklist, stores)

    async def turn_off(self, *, actor: User, list_id: UUID) -> ListChange:
        await self._checklists.lock(list_id)
        checklist = await self.deal_list(actor=actor, list_id=list_id)
        return await self._save_stores(actor, checklist, frozenset())

    async def deal_messages(self, *, actor: User, list_id: UUID) -> DealMessagesView:
        """The list's open items, and which of them new-deal messages leave out."""
        checklist = await self.deal_list(actor=actor, list_id=list_id)
        items = [item for item in await self._items.for_list(list_id) if not item.is_completed]
        muted = await self._deals.muted_items(list_id)
        return DealMessagesView(checklist=checklist, items=items, muted=frozenset(muted))

    async def set_deal_messages(
        self, *, actor: User, item_id: UUID, on: bool
    ) -> tuple[ListChange, DealMessagesView, ListItem]:
        """Turn new-deal messages about an item off or back on, for everyone on its list.
        Any member may. The item keeps its 🏷 price and its offers on the Deals screen.

        If the item already was so, nothing changes and there is no one to tell.
        """
        item, _ = await self._require_deal_item(actor, item_id)
        # Checked again under the lock, taken only for members: the item may have just been
        # removed, or the actor may have just left.
        await self._checklists.lock(item.list_id)
        item, checklist = await self._require_deal_item(actor, item_id)
        others: list[User] = []
        if await self._deals.set_muted(item.id, not on, at=self._clock()):
            others = await other_members(self._checklists, self._users, checklist.id, actor)
        view = await self.deal_messages(actor=actor, list_id=checklist.id)
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=others), view, item

    async def _require_deal_item(self, actor: User, item_id: UUID) -> tuple[ListItem, Checklist]:
        """The item and its shopping list, if ``actor`` is a member of it. The list comes
        from the item, never from callback data."""
        item = await self._items.get(item_id)
        if item is None:
            raise ItemNotFoundError
        try:
            checklist = await self.deal_list(actor=actor, list_id=item.list_id)
        except ListNotFoundError:
            # The button came from someone else's list, or the actor has left it.
            raise ItemNotFoundError from None
        return item, checklist

    async def record_run(self, run: DealRun) -> None:
        """Save what a run of the deals job did, and forget runs older than ``RUNS_KEPT``."""
        await self._deals.add_run(run)
        await self._deals.delete_runs_before(run.started_at - RUNS_KEPT)
        await self._uow.commit()

    async def needs_matching(self, *, actor: User, list_id: UUID) -> bool:
        """Whether showing the list's deals asks the AI model first, which takes a while."""
        await self.deal_list(actor=actor, list_id=list_id)
        today = store_date(self._clock())
        if self._budget is not None and not self._budget.left(actor.id, today):
            return False
        return await self._deals.needs_matching(list_id)

    async def deals(self, *, actor: User, list_id: UUID) -> DealsView:
        """The list's deals, matching its items with offers first if that is due."""
        checklist = await self.deal_list(actor=actor, list_id=list_id)
        today = store_date(self._clock())
        check_failed = limit_reached = False
        if await self._deals.needs_matching(list_id):
            if self._budget is not None and not self._budget.take(actor.id, today):
                limit_reached = True
            else:
                try:
                    await self._match(checklist)
                except ExtractionError as error:
                    # Shown as such, with the deals found before: the model is often busy.
                    logger.warning("Could not match list %s with offers: %s", list_id, error)
                    check_failed = True
        items = [item for item in await self._items.for_list(list_id) if not item.is_completed]
        matched = await self._deals.matched_offers(list_id, today=today)
        return DealsView(
            checklist=checklist,
            items=items,
            offers={item.id: matched[item.id] for item in items if item.id in matched},
            today=today,
            check_failed=check_failed,
            limit_reached=limit_reached,
        )

    async def match_lists(self) -> MatchReport:
        """Match every list that is due (the daily job, after importing leaflets)."""
        report = MatchReport()
        for list_id in await self._deals.lists_needing_matching():
            checklist = await self._checklists.get(list_id)
            if checklist is None:
                continue
            try:
                await self._match(checklist)
            except QuotaExhaustedError:
                report.quota_exhausted = True
                break
            except ModelBusyError as error:
                report.postponed += 1
                logger.warning("Gemini is too busy for list %s; it stays due: %s", list_id, error)
                continue
            except ExtractionError as error:
                report.failures.append(f"list {list_id}: {error}")
                continue
            report.matched += 1
        return report

    async def new_deal_notices(self) -> list[DealNotice]:
        """Deals for open items in offers saved since each list's members were last told,
        and the members to tell (the daily job, after matching).

        Each matched list is told what its last match found, even if it changed since and
        could not be matched again (Gemini busy or out of quota): its morning news does not
        wait for that. It counts as told up to that match, deals or not, so no offer is
        announced twice, and offers saved since, not matched yet, stay news for later. An
        item added after that match counts as added after its members were told: an offer
        from before the match is no news for it, even once it is matched."""
        today = store_date(self._clock())
        notices: list[DealNotice] = []
        for list_id in await self._deals.lists_to_tell():
            # The match and its time are read under the list's lock: a match saved in between
            # (someone opening the Deals screen) would be told but not counted as told.
            await self._checklists.lock(list_id)
            matched_at = await self._deals.matched_at(list_id)
            checklist = await self._checklists.get(list_id)
            if checklist is None or matched_at is None:
                continue
            new = await self._deals.new_deals(list_id, today=today)
            await self._deals.set_notified_at(list_id, matched_at)
            # Muted items' deals count as told too: turning them back on does not announce
            # what came while they were off.
            muted = await self._deals.muted_items(list_id)
            items = [
                item
                for item in await self._items.for_list(list_id)
                if item.id in new and not item.is_completed and item.id not in muted
            ]
            if not items:
                continue
            members = await self._checklists.members(list_id)
            notices.append(
                DealNotice(
                    checklist=checklist,
                    deals=[(item, new[item.id]) for item in items],
                    today=today,
                    notify=await self._users.get_many([m.user_id for m in members]),
                )
            )
        await self._uow.commit()
        return notices

    async def _save_stores(
        self, actor: User, checklist: Checklist, stores: Set[Store]
    ) -> ListChange:
        others: list[User] = []
        now = self._clock()
        added = frozenset(stores) - checklist.deal_stores
        if checklist.set_deal_stores(stores, now=now):
            await self._checklists.update(checklist)
            await self._deals.forget_matches(checklist.id)
            if added:
                # A new store's offers saved before now are deals members see when they look;
                # its new-deal messages are about leaflets that come later. The other stores'
                # news not told yet stays news.
                await self._deals.set_notified_at(checklist.id, now, stores=added)
            others = await other_members(self._checklists, self._users, checklist.id, actor)
        # Commit even if nothing changed, to release the lock.
        await self._uow.commit()
        return ListChange(checklist=checklist, notify=others)

    async def _match(self, checklist: Checklist) -> None:
        """Ask the model which offers the list's open items are, and save its answer.

        On any failure nothing is left uncommitted, so the caller may tell the user at once.
        """
        try:
            # Read under the lock: a change being saved right now is either seen or stamped
            # after ``read_at``.
            await self._checklists.lock(checklist.id)
            read_at = self._clock()
            today = store_date(read_at)
            items = [i for i in await self._items.for_list(checklist.id) if not i.is_completed]
            offers: list[Offer] = []
            if items and checklist.deal_stores:
                offers = await self._deals.current_offers(checklist.deal_stores, today=today)
            words: dict[UUID, list[str]] = {}
            if offers:
                words = await self._deals.search_words([item.id for item in items])
            # Released while the model thinks: nobody must wait for it.
            await self._uow.commit()

            found: dict[UUID, list[UUID]] = {}
            if offers:
                words |= await self._new_search_words(checklist.id, items, words)
                candidates = find_candidates(items, words, offers, today)
                if candidates:
                    found = await self._matcher.match(candidates)

            await self._checklists.lock(checklist.id)
            current = await self._checklists.get(checklist.id)
            if current is not None and current.deal_stores == checklist.deal_stores:
                matches = best_matches(found, offers, today)
                await self._deals.replace_matches(checklist.id, matches, matched_at=read_at)
            await self._uow.commit()
        except Exception:
            await self._uow.rollback()
            raise

    async def _new_search_words(
        self, list_id: UUID, items: Sequence[ListItem], known: Mapping[UUID, list[str]]
    ) -> dict[UUID, list[str]]:
        """Ask the model for the search words of the items never asked about, and save them
        at once: a failure further on must not waste the answer.

        Kept per item, never shared between lists: the words come from a prompt with the
        list's other item names in it, which only its members write. An item asks once,
        even when it gets no words, so that the list is not left due; a new item with the
        same name asks again, which also gets over a poor answer.
        """
        asked: dict[str, list[ListItem]] = {}  # "Mleko" and "mleko!" in one list ask once
        for item in items:
            if item.id not in known:
                # A title of no letters or digits ("🥛") folds to nothing: it asks alone.
                asked.setdefault(fold(item.title) or f"#{item.id}", []).append(item)
        if not asked:
            return {}
        titles = {key: alike[0].title for key, alike in asked.items()}
        answer = await self._matcher.search_words(list(titles.values()))
        new = {
            item.id: answer.get(titles[key], []) for key, alike in asked.items() for item in alike
        }
        if new:
            # Under the list's lock, which deleting an item takes too: no item goes between
            # checking that it exists and saving its words.
            await self._checklists.lock(list_id)
            await self._deals.save_search_words(new)
            await self._uow.commit()
        return new


def find_candidates(
    items: Sequence[ListItem],
    words: Mapping[UUID, Sequence[str]],
    offers: Sequence[Offer],
    today: date,
) -> list[tuple[ListItem, list[Offer]]]:
    """The offers each item's search words find, for the model to pick from: up to
    ``MAX_RUNNING_CANDIDATES`` running today and ``MAX_LATER_CANDIDATES`` starting later,
    those found by more specific words first, then the cheapest. A promotion without a price
    ("1+1 gratis") counts as cheap. Items whose words find nothing are left out."""
    search = OfferSearch(offers)
    found: list[tuple[ListItem, list[Offer]]] = []
    for item in items:
        named = search.find(words.get(item.id, ()))
        if not named:
            continue
        ranked = sorted(
            named, key=lambda pair: (-pair[1], pair[0].price_grosze or 0, pair[0].product)
        )
        running = [offer for offer, _ in ranked if offer.runs_on(today)]
        later = [offer for offer, _ in ranked if not offer.runs_on(today)]
        found.append((item, [*running[:MAX_RUNNING_CANDIDATES], *later[:MAX_LATER_CANDIDATES]]))
    return found


def best_matches(
    found: Mapping[UUID, Sequence[UUID]], offers: Sequence[Offer], today: date
) -> dict[UUID, list[UUID]]:
    """Each item's matches worth keeping: the ``MAX_MATCHES_PER_ITEM`` cheapest running today
    and as many of those starting later. So the 🏷 price on an item, the cheapest offer
    running today, is never cut, and neither is a cheap one in next week's leaflet, which a
    new-deal message can then announce."""
    by_id = {offer.id: offer for offer in offers}
    kept: dict[UUID, list[UUID]] = {}
    for item_id, offer_ids in found.items():
        matched = [by_id[i] for i in dict.fromkeys(offer_ids) if i in by_id]
        running = cheapest_first(o for o in matched if o.runs_on(today))
        later = cheapest_first(o for o in matched if not o.runs_on(today))
        kept[item_id] = [
            o.id for o in [*running[:MAX_MATCHES_PER_ITEM], *later[:MAX_MATCHES_PER_ITEM]]
        ]
    return kept
