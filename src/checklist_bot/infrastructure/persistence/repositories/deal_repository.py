"""SQLAlchemy implementation of ``DealRepository``."""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    and_,
    delete,
    exists,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from checklist_bot.domain.entities import DealRun, Leaflet, Offer
from checklist_bot.domain.entities.deals import cheapest_first
from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.persistence.models import (
    ChecklistModel,
    DealRunModel,
    ItemDealModel,
    ItemSearchWordsModel,
    LeafletModel,
    ListDealStoreModel,
    ListItemModel,
    MutedDealItemModel,
    OfferModel,
)


class SqlAlchemyDealRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def leaflets_of(self, store: Store) -> dict[str, Leaflet]:
        rows = await self._session.scalars(select(LeafletModel).where(LeafletModel.store == store))
        return {row.source_id: _leaflet(row) for row in rows}

    async def offers_of(self, leaflet_id: UUID) -> list[Offer]:
        rows = await self._session.scalars(
            select(OfferModel).where(OfferModel.leaflet_id == leaflet_id).order_by(OfferModel.page)
        )
        return [_offer(row) for row in rows]

    async def add_run(self, run: DealRun) -> None:
        self._session.add(
            DealRunModel(
                id=run.id,
                started_at=run.started_at,
                finished_at=run.finished_at,
                leaflets_imported=run.leaflets_imported,
                offers_imported=run.offers_imported,
                leaflets_deleted=run.leaflets_deleted,
                leaflets_postponed=run.leaflets_postponed,
                lists_matched=run.lists_matched,
                lists_postponed=run.lists_postponed,
                lists_told=run.lists_told,
                quota_exhausted=run.quota_exhausted,
                failure_count=run.failure_count,
                failures=list(run.failures),
                quota_day=run.quota_day,
                model_requests={str(key): count for key, count in run.model_requests.items()},
                keys_used_up={str(key): at.isoformat() for key, at in run.keys_used_up.items()},
            )
        )
        await self._session.flush()

    async def delete_runs_before(self, at: datetime) -> None:
        await self._session.execute(delete(DealRunModel).where(DealRunModel.started_at < at))

    async def save_leaflet(self, leaflet: Leaflet, offers: Sequence[Offer]) -> None:
        model = await self._session.get(LeafletModel, leaflet.id)
        if model is None:
            self._session.add(
                LeafletModel(
                    id=leaflet.id,
                    store=leaflet.store,
                    source_id=leaflet.source_id,
                    title=leaflet.title,
                    source_url=leaflet.source_url,
                    valid_from=leaflet.valid_from,
                    valid_until=leaflet.valid_until,
                    imported_at=leaflet.imported_at,
                    updated_at=leaflet.updated_at,
                    pages_read=leaflet.pages_read,
                    finished=leaflet.finished,
                )
            )
        else:
            model.updated_at = leaflet.updated_at
            model.pages_read = leaflet.pages_read
            model.finished = leaflet.finished
        # Flushed first: the offers reference the leaflet.
        await self._session.flush()
        self._session.add_all(
            OfferModel(
                id=offer.id,
                leaflet_id=offer.leaflet_id,
                store=offer.store,
                product=offer.product,
                price_grosze=offer.price_grosze,
                regular_price_grosze=offer.regular_price_grosze,
                promo=offer.promo,
                conditions=offer.conditions,
                valid_from=offer.valid_from,
                valid_until=offer.valid_until,
                page=offer.page,
                imported_at=leaflet.updated_at,
            )
            for offer in offers
        )
        await self._session.flush()

    async def delete_expired(self, *, before: date) -> int:
        still_running = exists().where(
            OfferModel.leaflet_id == LeafletModel.id, OfferModel.valid_until >= before
        )
        # One DELETE; the database cascades to the offers (foreign keys are on, DATABASE.md §5).
        result = await self._session.execute(
            delete(LeafletModel).where(LeafletModel.valid_until < before, ~still_running)
        )
        return cast(CursorResult[Any], result).rowcount

    async def current_offers(self, stores: Collection[Store], *, today: date) -> list[Offer]:
        rows = await self._session.scalars(
            select(OfferModel)
            .where(OfferModel.store.in_(stores), OfferModel.valid_until >= today)
            .order_by(OfferModel.store, OfferModel.product, OfferModel.id)
        )
        return [_offer(row) for row in rows]

    async def matched_offers(self, list_id: UUID, *, today: date) -> dict[UUID, list[Offer]]:
        return await self._matched(list_id, today=today)

    async def new_deals(self, list_id: UUID, *, today: date) -> dict[UUID, list[Offer]]:
        return await self._matched(list_id, today=today, new_only=True)

    async def lists_to_tell(self) -> list[UUID]:
        watched = exists().where(ListDealStoreModel.list_id == ChecklistModel.id)
        rows = await self._session.scalars(
            select(ChecklistModel.id)
            .where(watched, ChecklistModel.deals_matched_at.is_not(None))
            .order_by(ChecklistModel.id)
        )
        return list(rows)

    async def matched_at(self, list_id: UUID) -> datetime | None:
        matched_at: datetime | None = await self._session.scalar(
            select(ChecklistModel.deals_matched_at).where(ChecklistModel.id == list_id)
        )
        return matched_at

    async def set_notified_at(
        self, list_id: UUID, at: datetime, *, stores: Collection[Store] | None = None
    ) -> None:
        notified_at = ListDealStoreModel.notified_at
        query = update(ListDealStoreModel).where(
            ListDealStoreModel.list_id == list_id, or_(notified_at.is_(None), notified_at < at)
        )
        if stores is not None:
            query = query.where(ListDealStoreModel.store.in_(stores))
        await self._session.execute(query.values(notified_at=at))

    async def search_words(self, item_ids: Collection[UUID]) -> dict[UUID, list[str]]:
        if not item_ids:
            return {}
        rows = await self._session.execute(
            select(ItemSearchWordsModel.item_id, ItemSearchWordsModel.words).where(
                ItemSearchWordsModel.item_id.in_(item_ids)
            )
        )
        return {item_id: list(words) for item_id, words in rows}

    async def muted_items(self, list_id: UUID) -> set[UUID]:
        rows = await self._session.scalars(
            select(MutedDealItemModel.item_id)
            .join(ListItemModel, ListItemModel.id == MutedDealItemModel.item_id)
            .where(ListItemModel.list_id == list_id)
        )
        return set(rows)

    async def set_muted(self, item_id: UUID, muted: bool, *, at: datetime) -> bool:
        if muted:
            result = await self._session.execute(
                sqlite_insert(MutedDealItemModel)
                .values(item_id=item_id, muted_at=at)
                .on_conflict_do_nothing(index_elements=[MutedDealItemModel.item_id])
            )
        else:
            result = await self._session.execute(
                delete(MutedDealItemModel).where(MutedDealItemModel.item_id == item_id)
            )
        return cast(CursorResult[Any], result).rowcount > 0

    async def save_search_words(self, words: Mapping[UUID, Sequence[str]]) -> None:
        if not words:
            return
        existing = set(
            await self._session.scalars(select(ListItemModel.id).where(ListItemModel.id.in_(words)))
        )
        await self._session.execute(
            delete(ItemSearchWordsModel).where(ItemSearchWordsModel.item_id.in_(existing))
        )
        if existing:
            await self._session.execute(
                insert(ItemSearchWordsModel),
                [{"item_id": item_id, "words": list(words[item_id])} for item_id in existing],
            )

    async def replace_matches(
        self, list_id: UUID, matches: Mapping[UUID, Sequence[UUID]], *, matched_at: datetime
    ) -> None:
        await self._delete_matches(list_id)
        offer_ids = {offer_id for found in matches.values() for offer_id in found}
        item_ids = set(
            await self._session.scalars(
                select(ListItemModel.id).where(
                    ListItemModel.list_id == list_id, ListItemModel.id.in_(matches)
                )
            )
        )
        existing_offers = set(
            await self._session.scalars(select(OfferModel.id).where(OfferModel.id.in_(offer_ids)))
        )
        self._session.add_all(
            ItemDealModel(item_id=item_id, offer_id=offer_id)
            for item_id, found in matches.items()
            if item_id in item_ids
            for offer_id in dict.fromkeys(found)
            if offer_id in existing_offers
        )
        await self._set_matched_at(list_id, matched_at)
        await self._session.flush()

    async def forget_matches(self, list_id: UUID) -> None:
        await self._delete_matches(list_id)
        await self._set_matched_at(list_id, None)

    async def needs_matching(self, list_id: UUID) -> bool:
        due = await self._session.scalar(
            select(_needs_matching()).where(ChecklistModel.id == list_id)
        )
        return bool(due)

    async def lists_needing_matching(self) -> list[UUID]:
        rows = await self._session.scalars(
            select(ChecklistModel.id).where(_needs_matching()).order_by(ChecklistModel.id)
        )
        return list(rows)

    async def _delete_matches(self, list_id: UUID) -> None:
        list_items = select(ListItemModel.id).where(ListItemModel.list_id == list_id)
        await self._session.execute(
            delete(ItemDealModel).where(ItemDealModel.item_id.in_(list_items))
        )

    async def _matched(
        self,
        list_id: UUID,
        *,
        today: date,
        new_only: bool = False,
    ) -> dict[UUID, list[Offer]]:
        """The matched offers of the list's items that have not ended, cheapest first; with
        ``new_only``, those saved after the members were told about their store's offers."""
        query = (
            select(ItemDealModel.item_id, OfferModel)
            .join(OfferModel, OfferModel.id == ItemDealModel.offer_id)
            .join(ListItemModel, ListItemModel.id == ItemDealModel.item_id)
            .where(ListItemModel.list_id == list_id, OfferModel.valid_until >= today)
        )
        if new_only:
            # A NULL notified_at compares as unknown: no news yet.
            query = query.join(
                ListDealStoreModel,
                and_(
                    ListDealStoreModel.list_id == list_id,
                    ListDealStoreModel.store == OfferModel.store,
                ),
            ).where(OfferModel.imported_at > ListDealStoreModel.notified_at)
        by_item: dict[UUID, list[Offer]] = defaultdict(list)
        for item_id, offer in await self._session.execute(query):
            by_item[item_id].append(_offer(offer))
        return {item_id: cheapest_first(offers) for item_id, offers in by_item.items()}

    async def _set_matched_at(self, list_id: UUID, matched_at: datetime | None) -> None:
        await self._session.execute(
            update(ChecklistModel)
            .where(ChecklistModel.id == list_id)
            .values(deals_matched_at=matched_at)
        )


def _needs_matching() -> ColumnElement[bool]:
    """For a row of ``lists``: it watches stores, and was never matched since they were
    chosen, or an open item or one of its stores' leaflets changed after it was."""
    matched_at = ChecklistModel.deals_matched_at
    watched = ListDealStoreModel.list_id == ChecklistModel.id
    item_changed = exists().where(
        ListItemModel.list_id == ChecklistModel.id,
        ListItemModel.is_completed.is_(False),
        ListItemModel.updated_at > matched_at,
    )
    offers_changed = exists().where(
        watched,
        LeafletModel.store == ListDealStoreModel.store,
        LeafletModel.updated_at > matched_at,
    )
    return and_(exists().where(watched), or_(matched_at.is_(None), item_changed, offers_changed))


def _leaflet(row: LeafletModel) -> Leaflet:
    return Leaflet(
        id=row.id,
        store=row.store,
        source_id=row.source_id,
        title=row.title,
        source_url=row.source_url,
        valid_from=row.valid_from,
        valid_until=row.valid_until,
        imported_at=row.imported_at,
        updated_at=row.updated_at,
        pages_read=row.pages_read,
        finished=row.finished,
    )


def _offer(row: OfferModel) -> Offer:
    return Offer(
        id=row.id,
        leaflet_id=row.leaflet_id,
        store=row.store,
        product=row.product,
        price_grosze=row.price_grosze,
        regular_price_grosze=row.regular_price_grosze,
        promo=row.promo,
        conditions=row.conditions,
        valid_from=row.valid_from,
        valid_until=row.valid_until,
        page=row.page,
    )
