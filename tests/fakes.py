"""In-memory fakes of the application's ports, for service unit tests.

Repositories store copies, so a mutated entity is only "saved" through an explicit call,
as with the real ones.
"""

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from uuid import UUID

from checklist_bot.application.read_models import ChecklistSummary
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
from checklist_bot.domain.entities.deals import cheapest_first, fold
from checklist_bot.domain.enums import PhraseStatus, Store


class FakeUnitOfWork:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class FakeUserRepository:
    def __init__(self) -> None:
        self.users: dict[int, User] = {}
        self.writes = 0

    async def get_by_telegram_id(self, telegram_id: int) -> User | None:
        user = self.users.get(telegram_id)
        return None if user is None else replace(user)

    async def get_many(self, user_ids: Sequence[UUID]) -> list[User]:
        return [replace(user) for user in self.users.values() if user.id in user_ids]

    async def add(self, user: User) -> None:
        self.users[user.telegram_id] = replace(user)
        self.writes += 1

    async def update(self, user: User) -> None:
        self.users[user.telegram_id] = replace(user)
        self.writes += 1


class FakeItemRepository:
    def __init__(self) -> None:
        self.items: dict[UUID, ListItem] = {}

    async def add_many(self, items: Sequence[ListItem]) -> None:
        for item in items:
            self.items[item.id] = replace(item)

    async def get(self, item_id: UUID) -> ListItem | None:
        item = self.items.get(item_id)
        return None if item is None else replace(item)

    async def for_list(self, list_id: UUID) -> list[ListItem]:
        found = [replace(item) for item in self.items.values() if item.list_id == list_id]
        return sorted(found, key=lambda item: item.position)

    async def count_active(self, list_id: UUID) -> int:
        return sum(1 for item in await self.for_list(list_id) if not item.is_completed)

    async def max_position(self, list_id: UUID) -> int:
        return max((item.position for item in await self.for_list(list_id)), default=0)

    async def update(self, item: ListItem) -> None:
        self.items[item.id] = replace(item)

    async def delete(self, item_id: UUID) -> None:
        self.items.pop(item_id, None)

    async def delete_completed(self, list_id: UUID) -> int:
        done = [item.id for item in await self.for_list(list_id) if item.is_completed]
        for item_id in done:
            del self.items[item_id]
        return len(done)


class FakeChecklistRepository:
    def __init__(self, items: FakeItemRepository) -> None:
        self._items = items
        self.lists: dict[UUID, Checklist] = {}
        self.memberships: dict[tuple[UUID, UUID], ListMember] = {}

    async def add(self, checklist: Checklist, owner: ListMember) -> None:
        self.lists[checklist.id] = replace(checklist)
        await self.add_member(owner)

    async def add_member(self, member: ListMember) -> None:
        self.memberships[(member.list_id, member.user_id)] = member

    async def remove_member(self, list_id: UUID, user_id: UUID) -> None:
        self.memberships.pop((list_id, user_id), None)

    async def get(self, list_id: UUID) -> Checklist | None:
        checklist = self.lists.get(list_id)
        return None if checklist is None else replace(checklist)

    async def lock(self, list_id: UUID) -> None:
        """Nothing to do: service tests run one call at a time (see test_concurrency.py)."""

    async def update(self, checklist: Checklist) -> None:
        self.lists[checklist.id] = replace(checklist)

    async def get_member(self, list_id: UUID, user_id: UUID) -> ListMember | None:
        return self.memberships.get((list_id, user_id))

    async def members(self, list_id: UUID) -> list[ListMember]:
        found = [m for (lid, _), m in self.memberships.items() if lid == list_id]
        return sorted(found, key=lambda member: (not member.is_owner, member.joined_at))

    async def summaries_for_user(self, user_id: UUID) -> list[ChecklistSummary]:
        summaries = []
        for (list_id, member_id), member in self.memberships.items():
            if member_id != user_id:
                continue
            checklist = self.lists[list_id]
            items = await self._items.for_list(list_id)
            summaries.append(
                (
                    checklist.updated_at,
                    ChecklistSummary(
                        id=list_id,
                        name=checklist.name,
                        list_type=checklist.list_type,
                        role=member.role,
                        total_items=len(items),
                        done_items=sum(1 for item in items if item.is_completed),
                    ),
                )
            )
        return [summary for _, summary in sorted(summaries, key=lambda pair: pair[0], reverse=True)]

    async def touch(self, list_id: UUID, now: datetime) -> None:
        self.lists[list_id].updated_at = now

    async def delete(self, list_id: UUID) -> None:
        self.lists.pop(list_id, None)
        for key in [key for key in self.memberships if key[0] == list_id]:
            del self.memberships[key]
        for item in await self._items.for_list(list_id):
            await self._items.delete(item.id)


class FakeInvitationRepository:
    def __init__(self) -> None:
        self.invitations: dict[UUID, Invitation] = {}

    async def add(self, invitation: Invitation) -> None:
        self.invitations[invitation.id] = replace(invitation)

    async def get_by_token_hash(self, token_hash: str) -> Invitation | None:
        for invitation in self.invitations.values():
            if invitation.token_hash == token_hash:
                return replace(invitation)
        return None

    async def mark_accepted(self, invitation: Invitation) -> bool:
        if self.invitations[invitation.id].accepted_at is not None:
            return False
        self.invitations[invitation.id] = replace(invitation)
        return True


class FakeThankYouPhraseRepository:
    def __init__(self) -> None:
        self.phrases: dict[UUID, ThankYouPhrase] = {}

    async def add(self, phrase: ThankYouPhrase) -> bool:
        if any(saved.text_key == phrase.text_key for saved in self.phrases.values()):
            return False
        self.phrases[phrase.id] = replace(phrase)
        return True

    async def get(self, phrase_id: UUID) -> ThankYouPhrase | None:
        phrase = self.phrases.get(phrase_id)
        return None if phrase is None else replace(phrase)

    async def decide(self, phrase: ThankYouPhrase) -> bool:
        if self.phrases[phrase.id].status is not PhraseStatus.PENDING:
            return False
        self.phrases[phrase.id] = replace(phrase)
        return True

    async def approved_texts(self) -> list[str]:
        approved = [p for p in self.phrases.values() if p.status is PhraseStatus.APPROVED]
        approved.sort(key=lambda p: (p.decided_at or p.created_at, p.created_at, p.id))
        return [p.text for p in approved]

    async def pending_count(self, suggested_by: UUID | None = None) -> int:
        return sum(
            p.status is PhraseStatus.PENDING and suggested_by in (None, p.suggested_by)
            for p in self.phrases.values()
        )

    async def oldest_pending(self) -> ThankYouPhrase | None:
        pending = [p for p in self.phrases.values() if p.status is PhraseStatus.PENDING]
        return replace(min(pending, key=lambda p: (p.created_at, p.id))) if pending else None


class FakeDealRepository:
    """Matching needs the lists and items, as the real one reads their tables."""

    def __init__(
        self,
        checklists: FakeChecklistRepository | None = None,
        items: FakeItemRepository | None = None,
    ) -> None:
        self._items = items or FakeItemRepository()
        self._checklists = checklists or FakeChecklistRepository(self._items)
        self.leaflets: dict[UUID, Leaflet] = {}
        self.offers: dict[UUID, Offer] = {}
        self.matches: dict[UUID, list[UUID]] = {}  # item ID to offer IDs
        self.match_times: dict[UUID, datetime | None] = {}
        self.saved_at: dict[UUID, datetime] = {}  # offer ID to when it was saved
        self.runs: list[DealRun] = []
        self.notified_at: dict[tuple[UUID, Store], datetime] = {}
        self.words: dict[UUID, list[str]] = {}  # item ID to its search words
        self.muted: set[UUID] = set()  # item IDs

    async def leaflets_of(self, store: Store) -> dict[str, Leaflet]:
        return {
            leaflet.source_id: replace(leaflet)
            for leaflet in self.leaflets.values()
            if leaflet.store is store
        }

    async def offers_of(self, leaflet_id: UUID) -> list[Offer]:
        return [replace(o) for o in self.offers.values() if o.leaflet_id == leaflet_id]

    async def add_run(self, run: DealRun) -> None:
        self.runs.append(replace(run))

    async def delete_runs_before(self, at: datetime) -> None:
        self.runs = [run for run in self.runs if run.started_at >= at]

    async def save_leaflet(self, leaflet: Leaflet, offers: Sequence[Offer]) -> None:
        self.leaflets[leaflet.id] = replace(leaflet)
        for offer in offers:
            self.offers[offer.id] = replace(offer)
            self.saved_at[offer.id] = leaflet.updated_at

    async def delete_expired(self, *, before: date) -> int:
        running = {
            offer.leaflet_id for offer in self.offers.values() if offer.valid_until >= before
        }
        ended = [
            leaflet.id
            for leaflet in self.leaflets.values()
            if leaflet.valid_until < before and leaflet.id not in running
        ]
        for leaflet_id in ended:
            del self.leaflets[leaflet_id]
        self.offers = {
            offer.id: offer for offer in self.offers.values() if offer.leaflet_id not in ended
        }
        return len(ended)

    def leaflet(self, source_id: str) -> Leaflet:
        [leaflet] = [
            leaflet for leaflet in self.leaflets.values() if leaflet.source_id == source_id
        ]
        return leaflet

    def saved_offers(self, source_id: str) -> list[Offer]:
        leaflet_id = self.leaflet(source_id).id
        return [offer for offer in self.offers.values() if offer.leaflet_id == leaflet_id]

    async def current_offers(self, stores: Collection[Store], *, today: date) -> list[Offer]:
        return [
            replace(o) for o in self.offers.values() if o.store in stores and o.valid_until >= today
        ]

    async def matched_offers(self, list_id: UUID, *, today: date) -> dict[UUID, list[Offer]]:
        found: dict[UUID, list[Offer]] = {}
        for item in await self._items.for_list(list_id):
            offers = [self.offers[o] for o in self.matches.get(item.id, []) if o in self.offers]
            running = [replace(o) for o in offers if o.valid_until >= today]
            if running:
                found[item.id] = cheapest_first(running)
        return found

    async def replace_matches(
        self, list_id: UUID, matches: Mapping[UUID, Sequence[UUID]], *, matched_at: datetime
    ) -> None:
        await self.forget_matches(list_id)
        items = {item.id for item in await self._items.for_list(list_id)}
        for item_id, offer_ids in matches.items():
            kept = [o for o in dict.fromkeys(offer_ids) if o in self.offers]
            if item_id in items and kept:
                self.matches[item_id] = kept
        self.match_times[list_id] = matched_at

    async def forget_matches(self, list_id: UUID) -> None:
        for item in await self._items.for_list(list_id):
            self.matches.pop(item.id, None)
        self.match_times[list_id] = None

    async def needs_matching(self, list_id: UUID) -> bool:
        checklist = self._checklists.lists.get(list_id)
        if checklist is None or not checklist.deal_stores:
            return False
        matched_at = self.match_times.get(list_id)
        if matched_at is None:
            return True
        items = await self._items.for_list(list_id)
        return any(not item.is_completed and item.updated_at > matched_at for item in items) or any(
            leaflet.store in checklist.deal_stores and leaflet.updated_at > matched_at
            for leaflet in self.leaflets.values()
        )

    async def lists_needing_matching(self) -> list[UUID]:
        return [list_id for list_id in self._checklists.lists if await self.needs_matching(list_id)]

    async def lists_to_tell(self) -> list[UUID]:
        return [
            list_id
            for list_id, checklist in self._checklists.lists.items()
            if checklist.deal_stores and self.match_times.get(list_id) is not None
        ]

    async def matched_at(self, list_id: UUID) -> datetime | None:
        return self.match_times.get(list_id)

    async def new_deals(self, list_id: UUID, *, today: date) -> dict[UUID, list[Offer]]:
        watched = self._checklists.lists[list_id].deal_stores

        def is_new(offer: Offer) -> bool:
            since = self.notified_at.get((list_id, offer.store))
            return offer.store in watched and since is not None and self.saved_at[offer.id] > since

        matched = await self.matched_offers(list_id, today=today)
        new = {item_id: [o for o in offers if is_new(o)] for item_id, offers in matched.items()}
        return {item_id: offers for item_id, offers in new.items() if offers}

    async def set_notified_at(
        self, list_id: UUID, at: datetime, *, stores: Collection[Store] | None = None
    ) -> None:
        for store in self._checklists.lists[list_id].deal_stores if stores is None else stores:
            since = self.notified_at.get((list_id, store))
            if since is None or since < at:
                self.notified_at[(list_id, store)] = at

    async def search_words(self, item_ids: Collection[UUID]) -> dict[UUID, list[str]]:
        return {i: list(self.words[i]) for i in item_ids if i in self.words}

    async def save_search_words(self, words: Mapping[UUID, Sequence[str]]) -> None:
        for item_id, found in words.items():
            if item_id in self._items.items:
                self.words[item_id] = list(found)

    async def muted_items(self, list_id: UUID) -> set[UUID]:
        return {item.id for item in await self._items.for_list(list_id) if item.id in self.muted}

    async def set_muted(self, item_id: UUID, muted: bool, *, at: datetime) -> bool:
        if (item_id in self.muted) is muted:
            return False
        if muted:
            self.muted.add(item_id)
        else:
            self.muted.discard(item_id)
        return True


class FakeItemMatcher:
    """Matches an item with those of its candidates whose product starts with a word planted
    for it. Its search word is that word, or the title itself when none is planted, so that
    an unplanted item still reaches ``match`` when offers start like its title."""

    def __init__(self) -> None:
        self.words: dict[str, str] = {}  # item title to the first word of its products
        self.word_calls: list[list[str]] = []  # titles asked for search words
        self.calls: list[tuple[list[str], list[str]]] = []  # item titles, candidate products
        self.failure: Exception | None = None
        # Runs while the model "thinks" about a match, to change the list meanwhile.
        self.meanwhile: Callable[[], Awaitable[None]] | None = None

    async def search_words(self, titles: Sequence[str]) -> dict[str, list[str]]:
        self.word_calls.append(list(titles))
        if self.failure is not None:
            raise self.failure
        return {title: [fold(self.words.get(title, title))] for title in titles}

    async def match(
        self, candidates: Sequence[tuple[ListItem, Sequence[Offer]]]
    ) -> dict[UUID, list[UUID]]:
        self.calls.append(
            (
                [item.title for item, _ in candidates],
                [o.product for _, offers in candidates for o in offers],
            )
        )
        if self.meanwhile is not None:
            await self.meanwhile()
        if self.failure is not None:
            raise self.failure
        found: dict[UUID, list[UUID]] = {}
        for item, offers in candidates:
            word = self.words.get(item.title)
            ids = [o.id for o in offers if word and o.product.startswith(word)]
            if ids:
                found[item.id] = ids
        return found
