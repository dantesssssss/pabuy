"""SqlAlchemyDealRepository against a real SQLite file: storing leaflets, dropping ended ones."""

from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.domain.entities import Leaflet, Offer
from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.persistence.models import OfferModel
from checklist_bot.infrastructure.persistence.repositories.deal_repository import (
    SqlAlchemyDealRepository,
)

NOW = datetime(2026, 12, 15, 5, 0, tzinfo=UTC)


def leaflet(source_id: str, valid_until: date, store: Store = Store.LIDL) -> Leaflet:
    return Leaflet.create(
        store=store,
        source_id=source_id,
        title=f"Leaflet {source_id}",
        source_url=f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/{source_id}",
        valid_from=date(2026, 12, 7),
        valid_until=valid_until,
        now=NOW,
    )


def offer(of: Leaflet, product: str, valid_until: date | None = None) -> Offer:
    return Offer.create(
        leaflet=of,
        product=product,
        price_grosze=199,
        regular_price_grosze=None,
        promo=None,
        conditions=None,
        valid_from=None,
        valid_until=valid_until,
        page=1,
    )


async def count_offers(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(OfferModel)) or 0


async def test_leaflets_are_known_per_store_with_how_far_they_were_read(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        deals = SqlAlchemyDealRepository(session)
        lidl = leaflet("lidl-1", date(2026, 12, 20))
        lidl.read_through(4, now=NOW)
        await deals.save_leaflet(lidl, [offer(lidl, "Mleko")])
        await deals.save_leaflet(leaflet("hebe-1", date(2026, 12, 24), Store.HEBE), [])
        await session.commit()

    async with session_factory() as session:
        deals = SqlAlchemyDealRepository(session)
        known = await deals.leaflets_of(Store.LIDL)
        assert set(known) == {"lidl-1"}
        assert known["lidl-1"] == lidl
        assert set(await deals.leaflets_of(Store.HEBE)) == {"hebe-1"}
        assert await deals.leaflets_of(Store.AUCHAN) == {}


async def test_saving_again_records_progress_and_adds_the_new_offers(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    lidl = leaflet("lidl-1", date(2026, 12, 20))
    first, second = offer(lidl, "Mleko"), offer(lidl, "Masło")
    async with session_factory() as session:
        deals = SqlAlchemyDealRepository(session)
        lidl.read_through(4, now=NOW)
        await deals.save_leaflet(lidl, [first])
        await session.commit()

    async with session_factory() as session:
        deals = SqlAlchemyDealRepository(session)
        lidl.read_through(8, now=NOW)
        lidl.finish()
        await deals.save_leaflet(lidl, [second])
        await session.commit()

    async with session_factory() as session:
        deals = SqlAlchemyDealRepository(session)
        saved = (await deals.leaflets_of(Store.LIDL))["lidl-1"]
        assert (saved.pages_read, saved.finished) == (8, True)
        assert sorted(o.product for o in await deals.offers_of(lidl.id)) == ["Masło", "Mleko"]
        assert await count_offers(session) == 2


async def test_ended_leaflets_are_deleted_with_their_offers(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        deals = SqlAlchemyDealRepository(session)
        ended = leaflet("ended", date(2026, 12, 14))
        # Ended too, but its milk price runs to Sunday: kept until then.
        running_offer = leaflet("running-offer", date(2026, 12, 14))
        current = leaflet("current", date(2026, 12, 15))
        await deals.save_leaflet(ended, [offer(ended, "Mleko"), offer(ended, "Masło")])
        await deals.save_leaflet(
            running_offer,
            [offer(running_offer, "Mleko", date(2026, 12, 20)), offer(running_offer, "Kawa")],
        )
        await deals.save_leaflet(current, [offer(current, "Jajka")])
        await session.commit()

        deleted = await deals.delete_expired(before=date(2026, 12, 15))
        await session.commit()

        assert deleted == 1
        assert set(await deals.leaflets_of(Store.LIDL)) == {"running-offer", "current"}
        assert await count_offers(session) == 3
