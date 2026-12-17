"""Leaflets and offers read from them: what is kept, cut, replaced or refused."""

from datetime import UTC, date, datetime

import pytest

from checklist_bot.domain.entities import Leaflet, Offer
from checklist_bot.domain.entities.deals import (
    MAX_PRODUCT_LENGTH,
    OfferSearch,
    cheapest_first,
    deal_notices_due,
    fold,
    store_date,
)
from checklist_bot.domain.enums import Store
from checklist_bot.domain.exceptions import InvalidLeafletDataError

NOW = datetime(2026, 12, 15, 5, 0, tzinfo=UTC)


def leaflet(
    valid_from: date = date(2026, 12, 14), valid_until: date = date(2026, 12, 16)
) -> Leaflet:
    return Leaflet.create(
        store=Store.LIDL,
        source_id="01a26d91-aaeb-79db-850e-f6910b53f28d",
        title="To się opłaca",
        source_url="https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/x",
        valid_from=valid_from,
        valid_until=valid_until,
        now=NOW,
    )


def offer(**changes: object) -> Offer:
    fields: dict[str, object] = {
        "product": "Masło Ekstra 200 g",
        "price_grosze": 299,
        "regular_price_grosze": 599,
        "promo": "-50%",
        "conditions": "z kartą Moja Biedronka",
        "valid_from": None,
        "valid_until": None,
        "page": 4,
    } | changes
    return Offer.create(leaflet=leaflet(), **fields)  # type: ignore[arg-type]


def test_store_dates_are_polish_calendar_dates() -> None:
    """23:30 UTC on the 14th is already the 15th in Warsaw, where the leaflets' days are."""
    assert store_date(datetime(2026, 12, 14, 23, 30, tzinfo=UTC)) == date(2026, 12, 15)
    assert store_date(datetime(2026, 7, 14, 21, 59, tzinfo=UTC)) == date(2026, 7, 14)


@pytest.mark.parametrize(
    ("now", "due"),
    [
        (datetime(2026, 12, 15, 10, 59, 59, tzinfo=UTC), False),  # 11:59:59 in Warsaw
        (datetime(2026, 12, 15, 11, 0, tzinfo=UTC), True),  # noon
        (datetime(2026, 12, 15, 22, 59, tzinfo=UTC), True),  # 23:59
        (datetime(2026, 12, 15, 23, 0, tzinfo=UTC), False),  # midnight, the next day
        (datetime(2026, 7, 14, 9, 59, tzinfo=UTC), False),  # 11:59 in summer time
        (datetime(2026, 7, 14, 10, 0, tzinfo=UTC), True),
    ],
)
def test_members_hear_of_new_deals_from_noon_in_poland(now: datetime, due: bool) -> None:
    assert deal_notices_due(now) is due


def test_a_leaflet_that_ends_before_it_starts_is_refused() -> None:
    with pytest.raises(InvalidLeafletDataError):
        leaflet(valid_from=date(2026, 12, 16), valid_until=date(2026, 12, 14))


def test_an_offer_without_dates_runs_as_long_as_its_leaflet() -> None:
    made = offer()

    assert (made.valid_from, made.valid_until) == (date(2026, 12, 14), date(2026, 12, 16))
    assert made.store is Store.LIDL


def test_an_offer_may_run_past_its_leaflet() -> None:
    """A week's milk price printed in a three-day leaflet."""
    made = offer(valid_from=date(2026, 12, 14), valid_until=date(2026, 12, 20))

    assert made.valid_until == date(2026, 12, 20)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (date(2025, 12, 14), date(2025, 12, 16)),  # the year misread
        (date(2026, 12, 16), date(2026, 12, 14)),  # ends before it starts
    ],
)
def test_implausible_offer_dates_fall_back_to_the_leaflets(start: date, end: date) -> None:
    made = offer(valid_from=start, valid_until=end)

    assert (made.valid_from, made.valid_until) == (date(2026, 12, 14), date(2026, 12, 16))


def test_texts_are_normalised_and_cut_to_fit() -> None:
    made = offer(product="  Masło\n Ekstra " + "x" * 300, promo="  ", conditions=" z  kartą ")

    assert made.product.startswith("Masło Ekstra x")
    assert len(made.product) == MAX_PRODUCT_LENGTH
    assert made.product.endswith("…")
    assert made.promo is None
    assert made.conditions == "z kartą"


@pytest.mark.parametrize("price", [0, -100, 100_000_001])
def test_an_impossible_price_counts_as_no_price(price: int) -> None:
    assert offer(price_grosze=price).price_grosze is None


def test_an_offer_needs_a_price_or_a_promotion() -> None:
    assert offer(price_grosze=None, promo="1+1 gratis").price_grosze is None

    with pytest.raises(InvalidLeafletDataError):
        offer(price_grosze=None, promo=None)


def test_an_offer_needs_a_product_name() -> None:
    with pytest.raises(InvalidLeafletDataError):
        offer(product=" \n ")


def test_the_same_offer_printed_twice_has_one_key() -> None:
    teaser = offer(product="MASŁO Ekstra 200 g", page=1)
    inside = offer(product="Masło ekstra 200 g", page=4)
    other_price = offer(price_grosze=349)

    assert teaser.duplicate_key == inside.duplicate_key
    assert teaser.duplicate_key != other_price.duplicate_key


def test_reading_progress_only_moves_forward() -> None:
    read = leaflet()
    read.read_through(4, now=NOW)
    read.read_through(8, now=NOW)

    assert (read.pages_read, read.finished) == (8, False)
    with pytest.raises(InvalidLeafletDataError):
        read.read_through(4, now=NOW)


def test_offers_are_ranked_by_price_then_promotion_only_ones() -> None:
    butter = offer(product="Masło", price_grosze=599)
    cheap_butter = offer(product="Masło Polskie", price_grosze=449)
    two_for_one = offer(product="Masło Ekstra", price_grosze=None, promo="1+1 gratis")

    assert cheapest_first([two_for_one, butter, cheap_butter]) == [
        cheap_butter,
        butter,
        two_for_one,
    ]


def test_an_offer_runs_from_its_first_day_to_its_last() -> None:
    made = offer(valid_from=date(2026, 12, 15), valid_until=date(2026, 12, 16))

    assert [made.runs_on(date(2026, 12, d)) for d in (14, 15, 16, 17)] == [False, True, True, False]


@pytest.mark.parametrize(
    ("text", "folded"),
    [
        ("ŁACIATE Masło 3,2%", "laciate maslo 3 2"),
        ("Żółty ser \u2013 plastry", "zolty ser plastry"),  # an en dash
        ("Coca-Cola 0,5l", "coca cola 0 5l"),
        ("Milka™ czekolada", "milka czekolada"),  # not "milkaTM"
        ("  молоко  ", "молоко"),
        ("!!!", ""),
    ],
)
def test_text_is_folded_to_letters_and_digits_without_case_or_accents(
    text: str, folded: str
) -> None:
    assert fold(text) == folded


def test_a_search_word_finds_offers_with_a_word_starting_like_it() -> None:
    names = [
        "Serek wiejski 200 g",
        "Deser czekoladowy",
        "Filet z kurczaka",
        "Papier toaletowy 8 rolek",
        "Papier do pieczenia",
        "ŁACIATE Mleko 3,2%",
        "Pomidory krojone",
        "Pomidory w kawałkach, krojone",
    ]
    search = OfferSearch(offer(product=name) for name in names)

    def found(*words: str) -> list[str]:
        return [o.product for o, _ in search.find(words)]

    assert found("ser") == ["Serek wiejski 200 g"]  # not "Deser"
    assert found("kurczak") == ["Filet z kurczaka"]
    assert found("papier toalet") == ["Papier toaletowy 8 rolek"]
    assert found("pomidor krojon") == ["Pomidory krojone"]  # each part a beginning, in a row
    assert found("Łaciate", "kurczak") == ["Filet z kurczaka", "ŁACIATE Mleko 3,2%"]
    assert found() == []
    assert found("", "!!") == []


def test_each_offer_found_says_how_specific_its_word_was() -> None:
    search = OfferSearch([offer(product="Ser żółty Gouda"), offer(product="Serek wiejski")])

    found = search.find(["ser", "ser zolty"])

    assert [(o.product, length) for o, length in found] == [
        ("Ser żółty Gouda", len("ser zolty")),
        ("Serek wiejski", len("ser")),
    ]
