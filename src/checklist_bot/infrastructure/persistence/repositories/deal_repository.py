"""SQLAlchemy implementation of ``DealRepository``."""

from collections.abc import Sequence
from datetime import date
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from checklist_bot.domain.entities import Leaflet, Offer
from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.persistence.models import LeafletModel, OfferModel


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
                    pages_read=leaflet.pages_read,
                    finished=leaflet.finished,
                )
            )
        else:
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
