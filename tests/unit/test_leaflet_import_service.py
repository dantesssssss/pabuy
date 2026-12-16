"""The daily leaflet import: what it reads, what it saves, and how it copes with failures."""

from collections.abc import Sequence
from datetime import UTC, date, datetime

import pytest

from checklist_bot.application.interfaces.deals import (
    DealSourceError,
    ExtractionError,
    LeafletRef,
    ModelBusyError,
    OfferDraft,
    PageImage,
    PageRef,
    QuotaExhaustedError,
)
from checklist_bot.application.services.leaflet_import_service import (
    GROCERY_PROBE_REQUESTS,
    PAGES_PER_REQUEST,
    LeafletImportService,
)
from checklist_bot.domain.entities import Leaflet
from checklist_bot.domain.enums import Store
from fakes import FakeDealRepository, FakeUnitOfWork

# Tuesday 15 December 2026, 06:00 in Warsaw.
NOW = datetime(2026, 12, 15, 5, 0, tzinfo=UTC)
TODAY = date(2026, 12, 15)


def ref(
    source_id: str,
    *,
    store: Store = Store.LIDL,
    valid_from: date = date(2026, 12, 14),
    valid_until: date = date(2026, 12, 20),
) -> LeafletRef:
    return LeafletRef(
        store=store,
        source_id=source_id,
        title=f"Leaflet {source_id}",
        url=f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/x/{source_id}",
        valid_from=valid_from,
        valid_until=valid_until,
    )


def draft(page: int, product: str = "Masło Ekstra 200 g", price: int | None = 299) -> OfferDraft:
    return OfferDraft(
        product=product,
        price_grosze=price,
        regular_price_grosze=None,
        promo=None,
        conditions=None,
        valid_from=None,
        valid_until=None,
        page=page,
    )


class FakeSource:
    def __init__(self) -> None:
        self.listed: dict[Store, list[LeafletRef]] = {}
        self.page_counts: dict[str, int] = {}
        self.broken_stores: set[Store] = set()
        self.downloaded: list[str] = []

    async def current_leaflets(self, store: Store) -> list[LeafletRef]:
        if store in self.broken_stores:
            msg = "HTTP 500 for /sieci-handlowe/x"
            raise DealSourceError(msg)
        return self.listed.get(store, [])

    async def pages(self, leaflet: LeafletRef) -> list[PageRef]:
        count = self.page_counts.get(leaflet.source_id, 2)
        return [
            PageRef(number=n, url=f"https://cdn1.promotons.com/{leaflet.source_id}/{n}")
            for n in range(1, count + 1)
        ]

    async def download(self, page: PageRef) -> PageImage:
        self.downloaded.append(page.url)
        return PageImage(number=page.number, mime_type="image/webp", data=b"page")


class FakeExtractor:
    """Returns the offers planted per leaflet and page; raises what it is told to."""

    def __init__(self) -> None:
        self.offers: dict[tuple[str, int], list[OfferDraft]] = {}
        # Raised for every request about the leaflet.
        self.failures: dict[str, Exception] = {}
        # Raised once, for the request that starts with this page.
        self.failures_once: dict[tuple[str, int], Exception] = {}
        self.requests: list[tuple[str, list[int]]] = []

    async def extract(self, leaflet: LeafletRef, pages: Sequence[PageImage]) -> list[OfferDraft]:
        numbers = [page.number for page in pages]
        self.requests.append((leaflet.source_id, numbers))
        if leaflet.source_id in self.failures:
            raise self.failures[leaflet.source_id]
        if failure := self.failures_once.pop((leaflet.source_id, numbers[0]), None):
            raise failure
        return [o for n in numbers for o in self.offers.get((leaflet.source_id, n), [])]


@pytest.fixture
def source() -> FakeSource:
    return FakeSource()


@pytest.fixture
def extractor() -> FakeExtractor:
    return FakeExtractor()


@pytest.fixture
def deals() -> FakeDealRepository:
    return FakeDealRepository()


@pytest.fixture
def uow() -> FakeUnitOfWork:
    return FakeUnitOfWork()


@pytest.fixture
def service(
    deals: FakeDealRepository, uow: FakeUnitOfWork, source: FakeSource, extractor: FakeExtractor
) -> LeafletImportService:
    return LeafletImportService(deals, uow, source=source, extractor=extractor, clock=lambda: NOW)


async def test_a_new_leaflet_is_saved_with_its_offers(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
    uow: FakeUnitOfWork,
) -> None:
    source.listed[Store.LIDL] = [ref("a")]
    extractor.offers[("a", 1)] = [draft(1, "Masło Ekstra 200 g")]
    extractor.offers[("a", 2)] = [draft(2, "Mleko UHT 3,2% 1 l", 199)]

    report = await service.import_leaflets()

    assert [(r.source_id, count) for r, count in report.imported] == [("a", 2)]
    assert sorted(o.product for o in deals.saved_offers("a")) == [
        "Masło Ekstra 200 g",
        "Mleko UHT 3,2% 1 l",
    ]
    assert uow.commits >= 1
    assert report.failures == []


async def test_a_leaflet_already_imported_is_not_read_again(
    service: LeafletImportService, source: FakeSource, extractor: FakeExtractor
) -> None:
    source.listed[Store.LIDL] = [ref("a")]
    await service.import_leaflets()
    extractor.requests.clear()

    report = await service.import_leaflets()

    assert report.imported == []
    assert extractor.requests == []


@pytest.mark.parametrize(
    ("valid_from", "valid_until"),
    [
        (date(2026, 12, 7), date(2026, 12, 14)),  # ended yesterday
        (date(2026, 12, 23), date(2026, 12, 30)),  # starts more than a week ahead
    ],
)
async def test_leaflets_outside_the_coming_week_are_skipped(
    service: LeafletImportService, source: FakeSource, valid_from: date, valid_until: date
) -> None:
    source.listed[Store.LIDL] = [ref("a", valid_from=valid_from, valid_until=valid_until)]

    report = await service.import_leaflets()

    assert report.imported == []


async def test_next_weeks_leaflet_is_imported_ahead(
    service: LeafletImportService, source: FakeSource
) -> None:
    source.listed[Store.LIDL] = [
        ref("a", valid_from=date(2026, 12, 21), valid_until=date(2026, 12, 23))
    ]

    report = await service.import_leaflets()

    assert [r.source_id for r, _ in report.imported] == ["a"]


async def test_pages_go_to_the_model_a_few_at_a_time(
    service: LeafletImportService, source: FakeSource, extractor: FakeExtractor
) -> None:
    source.listed[Store.LIDL] = [ref("a")]
    source.page_counts["a"] = PAGES_PER_REQUEST + 1
    extractor.offers[("a", 1)] = [draft(1)]

    await service.import_leaflets()

    assert extractor.requests == [
        ("a", list(range(1, PAGES_PER_REQUEST + 1))),
        ("a", [PAGES_PER_REQUEST + 1]),
    ]


async def test_a_non_food_leaflet_is_given_up_after_its_first_pages_and_not_read_again(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    """Lidl's weekly catalogue is 68 pages of tools and textiles: no groceries to find."""
    source.listed[Store.LIDL] = [ref("catalogue")]
    source.page_counts["catalogue"] = 68

    first = await service.import_leaflets()
    second = await service.import_leaflets()

    assert len(extractor.requests) == GROCERY_PROBE_REQUESTS
    assert len(source.downloaded) == GROCERY_PROBE_REQUESTS * PAGES_PER_REQUEST
    assert [(r.source_id, count) for r, count in first.imported] == [("catalogue", 0)]
    assert deals.saved_offers("catalogue") == []
    assert deals.leaflet("catalogue").finished
    assert second.imported == []


async def test_groceries_found_early_mean_the_whole_leaflet_is_read(
    service: LeafletImportService, source: FakeSource, extractor: FakeExtractor
) -> None:
    source.listed[Store.LIDL] = [ref("food")]
    source.page_counts["food"] = 40
    extractor.offers[("food", 1)] = [draft(1)]

    await service.import_leaflets()

    assert len(extractor.requests) == 10


async def test_an_offer_printed_twice_is_saved_once(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    source.listed[Store.LIDL] = [ref("a")]
    extractor.offers[("a", 1)] = [draft(1, "MASŁO Ekstra 200 g")]
    extractor.offers[("a", 2)] = [draft(2, "Masło Ekstra 200 g")]

    await service.import_leaflets()

    assert [o.page for o in deals.saved_offers("a")] == [1]


async def test_unusable_offers_are_dropped_and_the_rest_kept(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    source.listed[Store.LIDL] = [ref("a")]
    extractor.offers[("a", 1)] = [draft(1, "  "), draft(1, "Kawa", price=None), draft(1, "Mleko")]

    await service.import_leaflets()

    assert [o.product for o in deals.saved_offers("a")] == ["Mleko"]


async def test_a_failed_leaflet_is_not_saved_and_the_next_one_is_read(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    source.listed[Store.LIDL] = [ref("bad"), ref("good")]
    extractor.failures["bad"] = ExtractionError("Gemini answered HTTP 400")

    report = await service.import_leaflets()

    assert [r.source_id for r, _ in report.imported] == ["good"]
    assert set(await deals.leaflets_of(Store.LIDL)) == {"good"}
    assert report.failures == ["LIDL 'Leaflet bad': Gemini answered HTTP 400"]


async def test_a_store_that_cannot_be_read_does_not_stop_the_others(
    service: LeafletImportService, source: FakeSource
) -> None:
    source.broken_stores.add(Store.LIDL)
    source.listed[Store.BIEDRONKA] = [ref("b", store=Store.BIEDRONKA)]

    report = await service.import_leaflets()

    assert [r.source_id for r, _ in report.imported] == ["b"]
    assert report.failures == ["LIDL: HTTP 500 for /sieci-handlowe/x"]


async def test_a_used_up_quota_stops_reading_until_tomorrow_but_still_cleans_up(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    ended = Leaflet.create(
        store=Store.LIDL,
        source_id="old",
        title="Old",
        source_url="https://www.gazetkowo.pl/old",
        valid_from=date(2026, 12, 7),
        valid_until=date(2026, 12, 13),
        now=NOW,
    )
    await deals.save_leaflet(ended, [])
    source.listed[Store.LIDL] = [ref("a"), ref("b")]
    source.listed[Store.BIEDRONKA] = [ref("c", store=Store.BIEDRONKA)]
    extractor.failures["a"] = QuotaExhaustedError("Gemini answered HTTP 429")

    report = await service.import_leaflets()

    assert report.quota_exhausted
    assert report.failures == []
    assert [source_id for source_id, _ in extractor.requests] == ["a"]
    assert report.deleted == 1
    assert await deals.leaflets_of(Store.LIDL) == {}


async def test_a_leaflet_cut_short_by_the_quota_goes_on_where_it_stopped(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    """Lidl's food leaflet has 113 pages, more than one day's free quota may read."""
    source.listed[Store.LIDL] = [ref("long")]
    source.page_counts["long"] = 10
    extractor.offers[("long", 1)] = [draft(1, "Masło")]
    extractor.offers[("long", 2)] = [draft(2, "MASŁO")]  # the same offer again
    extractor.offers[("long", 9)] = [draft(9, "Masło"), draft(9, "Kawa")]
    extractor.failures_once[("long", 5)] = QuotaExhaustedError("Gemini answered HTTP 429")

    first = await service.import_leaflets()

    assert first.quota_exhausted
    assert first.imported == []
    assert deals.leaflet("long").pages_read == 4
    assert not deals.leaflet("long").finished
    assert [o.product for o in deals.saved_offers("long")] == ["Masło"]

    second = await service.import_leaflets()

    assert [(r.source_id, count) for r, count in second.imported] == [("long", 2)]
    assert [pages for _, pages in extractor.requests] == [
        [1, 2, 3, 4],
        [5, 6, 7, 8],
        [5, 6, 7, 8],
        [9, 10],
    ]
    assert sorted(o.product for o in deals.saved_offers("long")) == ["Kawa", "Masło"]
    assert deals.leaflet("long").finished


async def test_a_leaflet_that_fails_part_way_keeps_what_was_read(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    source.listed[Store.LIDL] = [ref("a")]
    source.page_counts["a"] = 8
    extractor.offers[("a", 1)] = [draft(1)]
    extractor.failures_once[("a", 5)] = ExtractionError("Gemini answered HTTP 500")

    report = await service.import_leaflets()

    assert report.failures == ["LIDL 'Leaflet a': Gemini answered HTTP 500"]
    assert deals.leaflet("a").pages_read == 4
    assert len(deals.saved_offers("a")) == 1

    await service.import_leaflets()

    assert extractor.requests[-1] == ("a", [5, 6, 7, 8])
    assert deals.leaflet("a").finished


async def test_a_leaflet_gemini_is_too_busy_for_waits_without_failing(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    source.listed[Store.LIDL] = [ref("busy"), ref("next")]
    source.page_counts["busy"] = 8
    extractor.offers[("busy", 1)] = [draft(1)]
    extractor.failures_once[("busy", 5)] = ModelBusyError("Gemini answered HTTP 503")

    report = await service.import_leaflets()

    assert report.failures == []
    assert report.postponed == ["LIDL 'Leaflet busy'"]
    assert [r.source_id for r, _ in report.imported] == ["next"]
    assert deals.leaflet("busy").pages_read == 4

    again = await service.import_leaflets()

    assert extractor.requests[-1] == ("busy", [5, 6, 7, 8])
    assert again.postponed == []
    assert deals.leaflet("busy").finished


async def test_a_non_food_leaflet_cut_short_is_given_up_after_the_same_pages(
    service: LeafletImportService,
    source: FakeSource,
    extractor: FakeExtractor,
    deals: FakeDealRepository,
) -> None:
    source.listed[Store.LIDL] = [ref("catalogue")]
    source.page_counts["catalogue"] = 68
    extractor.failures_once[("catalogue", 9)] = QuotaExhaustedError("Gemini answered HTTP 429")

    await service.import_leaflets()
    await service.import_leaflets()

    assert [pages[0] for _, pages in extractor.requests] == [1, 5, 9, 9]
    assert deals.leaflet("catalogue").finished


async def test_only_the_given_stores_are_read(
    service: LeafletImportService, source: FakeSource
) -> None:
    source.listed[Store.LIDL] = [ref("a")]
    source.listed[Store.HEBE] = [ref("h", store=Store.HEBE)]

    report = await service.import_leaflets([Store.HEBE])

    assert [r.source_id for r, _ in report.imported] == ["h"]
