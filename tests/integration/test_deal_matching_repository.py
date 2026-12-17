"""Deal search on lists against a real SQLite file: stores, matches, and when a list is due."""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.domain.entities import Checklist, Leaflet, ListItem, ListMember, Offer, User
from checklist_bot.domain.enums import ListType, Store
from checklist_bot.infrastructure.persistence.models import (
    ItemDealModel,
    ListDealStoreModel,
    MutedDealItemModel,
)
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.deal_repository import (
    SqlAlchemyDealRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)

type SessionFactory = async_sessionmaker[AsyncSession]

NOW = datetime(2026, 12, 15, 11, 0, tzinfo=UTC)
TODAY = date(2026, 12, 15)
LATER = NOW + timedelta(minutes=5)


async def shopping_list(
    session: AsyncSession, *titles: str, stores: tuple[Store, ...] = (Store.LIDL,)
) -> tuple[Checklist, list[ListItem]]:
    owner = User.register(telegram_id=hash(titles) % 10**9, first_name="U", username=None, now=NOW)
    await SqlAlchemyUserRepository(session).add(owner)
    checklist = Checklist.create(
        name="Groceries", list_type=ListType.SHOPPING, owner_id=owner.id, now=NOW
    )
    checklist.set_deal_stores(stores, now=NOW)
    checklists = SqlAlchemyChecklistRepository(session)
    await checklists.add(
        checklist, ListMember.owner(list_id=checklist.id, user_id=owner.id, now=NOW)
    )
    items = [
        ListItem.create(list_id=checklist.id, title=title, position=n, now=NOW)
        for n, title in enumerate(titles, start=1)
    ]
    await SqlAlchemyItemRepository(session).add_many(items)
    await session.flush()
    return checklist, items


async def leaflet_with(
    session: AsyncSession,
    *products: tuple[str, int],
    store: Store = Store.LIDL,
    valid_until: date = date(2026, 12, 20),
    now: datetime = NOW,
) -> list[Offer]:
    leaflet = Leaflet.create(
        store=store,
        source_id=f"{store.value}-{products[0][0]}-{valid_until}",
        title="Leaflet",
        source_url="https://www.gazetkowo.pl/x",
        valid_from=date(2026, 12, 7),
        valid_until=valid_until,
        now=now,
    )
    offers = [
        Offer.create(
            leaflet=leaflet,
            product=product,
            price_grosze=price,
            regular_price_grosze=None,
            promo=None,
            conditions=None,
            valid_from=None,
            valid_until=None,
            page=1,
        )
        for product, price in products
    ]
    await SqlAlchemyDealRepository(session).save_leaflet(leaflet, offers)
    return offers


async def count(session: AsyncSession, model: type[ItemDealModel | ListDealStoreModel]) -> int:
    return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_a_lists_stores_are_saved_and_go_with_the_list(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, _ = await shopping_list(session, stores=(Store.LIDL, Store.HEBE))
        checklists = SqlAlchemyChecklistRepository(session)
        loaded = await checklists.get(groceries.id)
        assert loaded is not None
        assert loaded.deal_stores == {Store.LIDL, Store.HEBE}

        loaded.set_deal_stores([Store.BIEDRONKA], now=LATER)
        await checklists.update(loaded)
        reloaded = await checklists.get(groceries.id)
        assert reloaded is not None
        assert reloaded.deal_stores == {Store.BIEDRONKA}

        await checklists.delete(groceries.id)
        assert await count(session, ListDealStoreModel) == 0


async def test_matches_come_cheapest_first_without_ended_offers(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, [milk, butter] = await shopping_list(session, "Mleko", "Masło")
        litre, cheap_litre = await leaflet_with(session, ("Mleko 1 l", 279), ("Mleko tanie", 249))
        [ended] = await leaflet_with(session, ("Mleko stare", 199), valid_until=date(2026, 12, 14))
        deals = SqlAlchemyDealRepository(session)

        await deals.replace_matches(
            groceries.id, {milk.id: [litre.id, ended.id, cheap_litre.id]}, matched_at=NOW
        )

        assert await deals.matched_offers(groceries.id, today=TODAY) == {
            milk.id: [cheap_litre, litre]
        }
        assert butter.id not in await deals.matched_offers(groceries.id, today=TODAY)


async def test_replacing_matches_leaves_out_what_is_gone_or_belongs_elsewhere(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, [milk, eggs] = await shopping_list(session, "Mleko", "Jajka")
        other, [others_milk] = await shopping_list(session, "Mleko innej listy")
        [litre] = await leaflet_with(session, ("Mleko 1 l", 279))
        [ten_eggs] = await leaflet_with(session, ("Jajka 10 szt.", 999))
        deals = SqlAlchemyDealRepository(session)
        await deals.replace_matches(other.id, {others_milk.id: [litre.id]}, matched_at=NOW)
        await deals.replace_matches(groceries.id, {eggs.id: [ten_eggs.id]}, matched_at=NOW)
        await SqlAlchemyItemRepository(session).delete(eggs.id)

        await deals.replace_matches(
            groceries.id,
            {
                milk.id: [litre.id, litre.id, ten_eggs.id.__class__(int=1)],  # repeat, unknown
                eggs.id: [ten_eggs.id],  # deleted meanwhile
                others_milk.id: [ten_eggs.id],  # another list's item
            },
            matched_at=LATER,
        )

        assert await deals.matched_offers(groceries.id, today=TODAY) == {milk.id: [litre]}
        assert await deals.matched_offers(other.id, today=TODAY) == {others_milk.id: [litre]}


async def test_a_list_is_due_until_matched_and_again_after_changes(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, [milk] = await shopping_list(session, "Mleko")
        unwatched, _ = await shopping_list(session, "Chleb", stores=())
        deals = SqlAlchemyDealRepository(session)
        items = SqlAlchemyItemRepository(session)

        assert await deals.needs_matching(groceries.id)
        assert not await deals.needs_matching(unwatched.id)
        assert await deals.lists_needing_matching() == [groceries.id]

        await deals.replace_matches(groceries.id, {}, matched_at=NOW)
        assert not await deals.needs_matching(groceries.id)

        # Ticked off: nothing to look for.
        milk.set_completed(True, by=groceries.owner_id, at=LATER)
        await items.update(milk)
        assert not await deals.needs_matching(groceries.id)

        # Unticked: look for it again.
        milk.set_completed(False, by=groceries.owner_id, at=LATER)
        await items.update(milk)
        assert await deals.needs_matching(groceries.id)
        await deals.replace_matches(groceries.id, {}, matched_at=LATER)

        await leaflet_with(session, ("Krem", 999), store=Store.HEBE, now=LATER + timedelta(1))
        assert not await deals.needs_matching(groceries.id)
        await leaflet_with(session, ("Mleko", 279), now=LATER + timedelta(1))
        assert await deals.needs_matching(groceries.id)

        await deals.forget_matches(groceries.id)
        assert await deals.lists_needing_matching() == [groceries.id]


async def test_a_new_item_makes_the_list_due(session_factory: SessionFactory) -> None:
    async with session_factory() as session, session.begin():
        groceries, _ = await shopping_list(session, "Mleko")
        deals = SqlAlchemyDealRepository(session)
        await deals.replace_matches(groceries.id, {}, matched_at=NOW)

        added = ListItem.create(list_id=groceries.id, title="Jajka", position=2, now=LATER)
        await SqlAlchemyItemRepository(session).add_many([added])

        assert await deals.needs_matching(groceries.id)


async def test_matches_go_with_their_item_and_with_an_ended_leaflet(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, [milk, butter] = await shopping_list(session, "Mleko", "Masło")
        [litre] = await leaflet_with(session, ("Mleko 1 l", 279), valid_until=date(2026, 12, 14))
        [block] = await leaflet_with(session, ("Masło 200 g", 599))
        deals = SqlAlchemyDealRepository(session)
        await deals.replace_matches(
            groceries.id, {milk.id: [litre.id], butter.id: [block.id]}, matched_at=NOW
        )
        assert await count(session, ItemDealModel) == 2

        await deals.delete_expired(before=TODAY)
        assert await count(session, ItemDealModel) == 1

        await SqlAlchemyItemRepository(session).delete(butter.id)
        assert await count(session, ItemDealModel) == 0


async def test_news_is_the_matched_offers_saved_since_members_were_told(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, [milk] = await shopping_list(session, "Mleko")
        [old] = await leaflet_with(session, ("Mleko stare", 249), now=NOW - timedelta(days=1))
        [new] = await leaflet_with(
            session, ("Mleko nowe", 279), valid_until=date(2026, 12, 21), now=LATER
        )
        deals = SqlAlchemyDealRepository(session)
        await deals.replace_matches(groceries.id, {milk.id: [old.id, new.id]}, matched_at=LATER)

        assert await deals.new_deals(groceries.id, today=TODAY) == {}  # never told: no news

        await deals.set_notified_at(groceries.id, NOW)
        assert await deals.new_deals(groceries.id, today=TODAY) == {milk.id: [new]}

        await deals.set_notified_at(groceries.id, LATER)
        assert await deals.new_deals(groceries.id, today=TODAY) == {}


async def test_every_matched_list_is_told_with_the_time_of_its_match(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        up_to_date, _ = await shopping_list(session, "Mleko")
        changed, [bread] = await shopping_list(session, "Chleb")
        never_matched, _ = await shopping_list(session, "Masło")
        unwatched, _ = await shopping_list(session, "Kawa", stores=())
        deals = SqlAlchemyDealRepository(session)
        for checklist in (up_to_date, changed, unwatched):
            await deals.replace_matches(checklist.id, {}, matched_at=NOW)
        # Ticked and unticked after the match: an open item changed.
        bread.set_completed(True, by=changed.owner_id, at=LATER)
        bread.set_completed(False, by=changed.owner_id, at=LATER)
        await SqlAlchemyItemRepository(session).update(bread)

        # Changed since its match, so due again, but its match still counts.
        assert set(await deals.lists_to_tell()) == {up_to_date.id, changed.id}
        assert await deals.matched_at(changed.id) == NOW
        assert await deals.matched_at(never_matched.id) is None
        assert changed.id in await deals.lists_needing_matching()
        assert never_matched.id in await deals.lists_needing_matching()


async def test_the_time_members_were_told_never_moves_back(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, [milk] = await shopping_list(session, "Mleko")
        [offer] = await leaflet_with(session, ("Mleko nowe", 279), now=LATER)
        deals = SqlAlchemyDealRepository(session)
        await deals.replace_matches(groceries.id, {milk.id: [offer.id]}, matched_at=LATER)
        await deals.set_notified_at(groceries.id, LATER)

        await deals.set_notified_at(groceries.id, NOW)  # an older match told nothing new

        assert await deals.new_deals(groceries.id, today=TODAY) == {}


async def test_news_is_told_per_store_and_a_kept_store_keeps_its_time(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, [milk] = await shopping_list(session, "Mleko")
        [lidl] = await leaflet_with(session, ("Mleko Lidl", 279), now=LATER)
        [hebe] = await leaflet_with(session, ("Mleko Hebe", 299), store=Store.HEBE, now=LATER)
        deals = SqlAlchemyDealRepository(session)
        checklists = SqlAlchemyChecklistRepository(session)
        await deals.set_notified_at(groceries.id, NOW)

        groceries.set_deal_stores([Store.LIDL, Store.HEBE], now=LATER)
        await checklists.update(groceries)
        await deals.replace_matches(groceries.id, {milk.id: [lidl.id, hebe.id]}, matched_at=LATER)

        # Lidl's time was kept; Hebe was not told about yet, so it has no news.
        assert await deals.new_deals(groceries.id, today=TODAY) == {milk.id: [lidl]}

        await deals.set_notified_at(groceries.id, NOW, stores=[Store.HEBE])
        assert await deals.new_deals(groceries.id, today=TODAY) == {milk.id: [lidl, hebe]}


async def test_search_words_are_saved_per_item_and_go_with_it(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        _, [milk, bread, gone] = await shopping_list(session, "молоко", "xyz", "Chleb")
        deals = SqlAlchemyDealRepository(session)
        items = SqlAlchemyItemRepository(session)
        await items.delete(gone.id)  # deleted while the model named its words

        await deals.save_search_words({milk.id: ["mleko"], bread.id: [], gone.id: ["chleb"]})
        await deals.save_search_words({milk.id: ["mleko", "mleczko"]})

        assert await deals.search_words([milk.id, bread.id, gone.id]) == {
            milk.id: ["mleko", "mleczko"],
            bread.id: [],  # asked, nothing usable: not asked again
        }
        assert await deals.search_words([]) == {}

        await items.delete(milk.id)
        assert await deals.search_words([milk.id]) == {}


async def test_muted_items_are_kept_per_list_and_go_with_their_item(
    session_factory: SessionFactory,
) -> None:
    async with session_factory() as session, session.begin():
        groceries, [milk, bread] = await shopping_list(session, "Mleko", "Chleb")
        other, [other_milk] = await shopping_list(session, "Mleko 2")
        deals = SqlAlchemyDealRepository(session)

        assert await deals.set_muted(milk.id, True, at=NOW) is True
        assert await deals.set_muted(milk.id, True, at=LATER) is False  # already muted
        assert await deals.set_muted(other_milk.id, True, at=NOW) is True
        assert await deals.set_muted(bread.id, False, at=NOW) is False  # never muted
        assert await deals.muted_items(groceries.id) == {milk.id}
        assert await deals.muted_items(other.id) == {other_milk.id}

        assert await deals.set_muted(other_milk.id, False, at=NOW) is True
        assert await deals.muted_items(other.id) == set()

        await SqlAlchemyItemRepository(session).delete(milk.id)
        await session.flush()
        assert await deals.muted_items(groceries.id) == set()
        left = await session.scalar(select(func.count()).select_from(MutedDealItemModel))
        assert left == 0
