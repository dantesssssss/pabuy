"""The deal search screens within Telegram's limits, and offers written as people read them."""

from datetime import UTC, date, datetime
from uuid import uuid4

from checklist_bot.application.read_models import DealNotice, DealsView
from checklist_bot.domain.entities import MAX_ACTIVE_ITEMS, Checklist, Leaflet, ListItem, Offer
from checklist_bot.domain.entities.list_item import MAX_ITEM_TITLE_LENGTH
from checklist_bot.domain.enums import ListType, Store
from checklist_bot.presentation.telegram.keyboards.checklists import DealStores, ShowDeals
from checklist_bot.presentation.telegram.keyboards.deals import SetDealStore, TurnOffDeals
from checklist_bot.presentation.telegram.texts import (
    MAX_NOTICE_ITEMS,
    deals_text,
    new_deals_text,
    price_text,
)

NOW = datetime(2026, 12, 15, 11, 0, tzinfo=UTC)
TODAY = date(2026, 12, 15)  # a Tuesday
# Telegram's limits: callback data in bytes, message text in characters.
CALLBACK_DATA_LIMIT = 64
MESSAGE_LIMIT = 4096


def groceries(*titles: str) -> tuple[Checklist, list[ListItem]]:
    checklist = Checklist.create(
        name="Groceries", list_type=ListType.SHOPPING, owner_id=uuid4(), now=NOW
    )
    checklist.set_deal_stores(Store, now=NOW)
    items = [
        ListItem.create(list_id=checklist.id, title=title, position=n, now=NOW)
        for n, title in enumerate(titles, start=1)
    ]
    return checklist, items


def offer(
    product: str = "Mleko 1 l",
    price: int | None = 279,
    *,
    regular: int | None = None,
    promo: str | None = None,
    conditions: str | None = None,
    valid_from: date = date(2026, 12, 14),
    valid_until: date = date(2026, 12, 20),
) -> Offer:
    leaflet = Leaflet.create(
        store=Store.BIEDRONKA,
        source_id="b1",
        title="Leaflet",
        source_url="https://www.gazetkowo.pl/x",
        valid_from=valid_from,
        valid_until=valid_until,
        now=NOW,
    )
    return Offer.create(
        leaflet=leaflet,
        product=product,
        price_grosze=price,
        regular_price_grosze=regular,
        promo=promo,
        conditions=conditions,
        valid_from=None,
        valid_until=None,
        page=1,
    )


def test_every_deal_callback_fits_telegrams_limit() -> None:
    list_id = uuid4()
    packed = [
        ShowDeals(list_id=list_id).pack(),
        DealStores(list_id=list_id).pack(),
        TurnOffDeals(list_id=list_id).pack(),
        *(
            SetDealStore(list_id=list_id, store=s, watch=w).pack()
            for s in Store
            for w in (True, False)
        ),
    ]

    assert max(len(data.encode()) for data in packed) <= CALLBACK_DATA_LIMIT


def test_prices_are_written_the_polish_way() -> None:
    assert [price_text(g) for g in (279, 5, 1000, 12990)] == [
        "2,79 zł",
        "0,05 zł",
        "10,00 zł",
        "129,90 zł",
    ]


def test_an_offer_shows_its_old_price_conditions_and_last_day() -> None:
    checklist, [milk, butter, coffee] = groceries("Mleko", "Masło", "Kawa")
    view = DealsView(
        checklist=checklist,
        items=[milk, butter, coffee],
        offers={
            milk.id: [offer(regular=379, conditions="z kartą Moja Biedronka")],
            butter.id: [offer("Masło 200 g", None, promo="1+1 gratis")],
            coffee.id: [
                offer("Kawa", 1999, regular=1999, valid_from=date(2026, 12, 17)),
            ],
        },
        today=TODAY,
    )

    text = deals_text(view)

    assert (
        "Biedronka: Mleko 1 l — <b>2,79 zł</b> (was 3,79 zł), z kartą Moja Biedronka, "
        "until Sun 20.12"
    ) in text
    assert "Biedronka: Masło 200 g — <b>1+1 gratis</b>, until Sun 20.12" in text
    assert "Biedronka: Kawa — <b>19,99 zł</b>, from Thu 17.12 to Sun 20.12" in text
    assert "At Lidl, Biedronka, Auchan, Rossmann, Hebe" in text


def test_a_full_list_of_long_deals_fits_one_message() -> None:
    titles = [f"{n:03d} " + "x" * (MAX_ITEM_TITLE_LENGTH - 4) for n in range(MAX_ACTIVE_ITEMS)]
    checklist, items = groceries(*titles)
    long_offer = offer("P" * 200, regular=99999, promo="-50% " * 4, conditions="C" * 200)
    view = DealsView(
        checklist=checklist,
        items=items,
        offers={item.id: [long_offer] * 5 for item in items},
        today=TODAY,
    )

    text = deals_text(view)

    assert len(text) < MESSAGE_LIMIT
    assert "more items." in text
    assert "and 2 more" in text  # offers past the three shown for an item


def test_items_without_deals_are_named_on_one_line() -> None:
    checklist, [milk, bread, eggs] = groceries("Mleko", "Chleb", "<Jajka>")
    view = DealsView(
        checklist=checklist,
        items=[milk, bread, eggs],
        offers={milk.id: [offer()]},
        today=TODAY,
    )

    assert "<i>No deals for Chleb, &lt;Jajka&gt;.</i>" in deals_text(view)


def test_a_user_past_the_daily_allowance_is_told_why_the_deals_are_older() -> None:
    checklist, [milk] = groceries("Mleko")
    view = DealsView(checklist=checklist, items=[milk], offers={}, today=TODAY, limit_reached=True)

    text = deals_text(view)

    assert "checked again tomorrow morning" in text
    assert "No deals for this list" not in text


def notice(checklist: Checklist, deals: list[tuple[ListItem, list[Offer]]]) -> DealNotice:
    return DealNotice(checklist=checklist, deals=deals, today=TODAY, notify=[])


def test_a_new_deals_message_names_each_items_cheapest_new_offer() -> None:
    checklist, [milk, eggs] = groceries("Mleko", "<Jajka>")
    text = new_deals_text(
        notice(
            checklist,
            [
                (milk, [offer(regular=379), offer("Mleko 2 l", 449)]),
                (eggs, [offer("Jajka 10 szt.", 999, valid_from=date(2026, 12, 17))]),
            ],
        )
    )

    assert text == (
        "🏷 New deals for 🛒 <b>Groceries</b>\n"
        "<b>Mleko</b> · Biedronka: Mleko 1 l — <b>2,79 zł</b> (was 3,79 zł), until Sun 20.12"
        " (and 1 more)\n"
        "<b>&lt;Jajka&gt;</b> · Biedronka: Jajka 10 szt. — <b>9,99 zł</b>, "
        "from Thu 17.12 to Sun 20.12"
    )


def test_a_new_deals_message_stays_short() -> None:
    titles = [f"{n:03d} " + "x" * (MAX_ITEM_TITLE_LENGTH - 4) for n in range(MAX_ACTIVE_ITEMS)]
    checklist, items = groceries(*titles)
    long_offer = offer("P" * 200, regular=99999, promo="-50% " * 4, conditions="C" * 200)

    text = new_deals_text(notice(checklist, [(item, [long_offer]) for item in items]))

    assert len(text) < MESSAGE_LIMIT
    assert text.count(" · ") <= MAX_NOTICE_ITEMS
    assert text.endswith("more items.")
