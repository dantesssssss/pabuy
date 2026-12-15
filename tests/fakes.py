"""In-memory fakes of the application's ports, for service unit tests.

Repositories store copies, so a mutated entity is only "saved" through an explicit call,
as with the real ones.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime
from uuid import UUID

from checklist_bot.application.read_models import ChecklistSummary
from checklist_bot.domain.entities import (
    Checklist,
    Invitation,
    Leaflet,
    ListItem,
    ListMember,
    Offer,
    User,
)
from checklist_bot.domain.enums import Store


class FakeUnitOfWork:
    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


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


class FakeDealRepository:
    def __init__(self) -> None:
        self.leaflets: dict[UUID, Leaflet] = {}
        self.offers: dict[UUID, Offer] = {}

    async def leaflets_of(self, store: Store) -> dict[str, Leaflet]:
        return {
            leaflet.source_id: replace(leaflet)
            for leaflet in self.leaflets.values()
            if leaflet.store is store
        }

    async def offers_of(self, leaflet_id: UUID) -> list[Offer]:
        return [replace(o) for o in self.offers.values() if o.leaflet_id == leaflet_id]

    async def save_leaflet(self, leaflet: Leaflet, offers: Sequence[Offer]) -> None:
        self.leaflets[leaflet.id] = replace(leaflet)
        for offer in offers:
            self.offers[offer.id] = replace(offer)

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
