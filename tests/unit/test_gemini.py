"""Gemini over REST: retries, quotas, what is sent, how answers become offer drafts, and
matching list items with offers.

The client talks to a local aiohttp server standing in for the API; waits are recorded, not
slept.
"""

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from checklist_bot.application.interfaces.deals import (
    ExtractionError,
    LeafletRef,
    ModelBusyError,
    PageImage,
    QuotaExhaustedError,
)
from checklist_bot.application.read_models import ModelUsage
from checklist_bot.domain.entities import Leaflet, ListItem, Offer
from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.deals import gemini
from checklist_bot.infrastructure.deals.gemini import (
    MAX_ATTEMPTS,
    OFFERS_SCHEMA,
    GeminiClient,
    GeminiItemMatcher,
    GeminiOfferExtractor,
    GeminiUsage,
    describe_error,
    item_matches,
    offer_drafts,
    parse_price,
    search_words_answer,
)

API_KEY = "test-gemini-key"
SECOND_KEY = "second-gemini-key"


def answer(payload: object, finish_reason: str = "STOP") -> dict[str, Any]:
    return {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps(payload)}]}, "finishReason": finish_reason}
        ]
    }


def quota_error(quota_id: str, retry_delay: str | None = None) -> dict[str, Any]:
    details: list[dict[str, Any]] = [
        {
            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
            "violations": [{"quotaId": quota_id, "quotaValue": "20"}],
        }
    ]
    if retry_delay:
        details.append(
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}
        )
    return {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "message": "You exceeded your current quota.",
            "details": details,
        }
    }


HIGH_DEMAND = {"error": {"code": 503, "status": "UNAVAILABLE", "message": "high demand"}}
DAILY_QUOTA = quota_error("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "41s")
NO_OFFERS = answer({"offers": []})


@dataclass
class FakeApi:
    """Answers each request with the next planted (status, body) and records what came in."""

    replies: list[tuple[int, Any]] = field(default_factory=list)
    requests: list[tuple[str, str | None, Any]] = field(default_factory=list)
    waits: list[float] = field(default_factory=list)

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append(
            (str(request.rel_url), request.headers.get("x-goog-api-key"), await request.json())
        )
        status, body = self.replies.pop(0)
        if isinstance(body, str):
            return web.Response(text=body, status=status, content_type="text/html")
        return web.json_response(body, status=status)

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


@pytest.fixture
async def client(api: FakeApi) -> AsyncIterator[GeminiClient]:
    app = web.Application()
    app.router.add_post("/{tail:.*}", api.handle)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        yield GeminiClient(
            session,
            api_keys=[API_KEY],
            model="gemini-3.5-flash-lite",
            min_interval=0,
            api_root=str(server.make_url("/v1beta/models")),
            sleep=api.sleep,
        )


async def test_the_key_goes_in_a_header_and_the_model_in_the_path(
    client: GeminiClient, api: FakeApi
) -> None:
    api.replies = [(200, NO_OFFERS)]

    assert await client.generate([{"text": "hi"}], OFFERS_SCHEMA) == {"offers": []}

    [(path, key, body)] = api.requests
    assert path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert key == API_KEY
    assert body["generationConfig"]["responseMimeType"] == "application/json"


async def test_high_demand_is_retried_after_a_wait(client: GeminiClient, api: FakeApi) -> None:
    api.replies = [(503, HIGH_DEMAND), (503, HIGH_DEMAND), (200, NO_OFFERS)]

    assert await client.generate([{"text": "hi"}], OFFERS_SCHEMA) == {"offers": []}

    assert api.waits == [5.0, 10.0]


async def test_an_error_page_that_is_not_json_is_judged_by_its_status(
    client: GeminiClient, api: FakeApi
) -> None:
    api.replies = [(502, "<html>Bad Gateway</html>"), (200, NO_OFFERS)]

    assert await client.generate([{"text": "hi"}], OFFERS_SCHEMA) == {"offers": []}

    assert api.waits == [5.0]


async def test_the_per_minute_limit_waits_as_long_as_gemini_asks(
    client: GeminiClient, api: FakeApi
) -> None:
    api.replies = [
        (429, quota_error("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "7s")),
        (200, NO_OFFERS),
    ]

    await client.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert api.waits == [7.0]


async def test_a_used_up_daily_quota_is_not_retried(client: GeminiClient, api: FakeApi) -> None:
    api.replies = [(429, quota_error("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "41s"))]

    with pytest.raises(QuotaExhaustedError):
        await client.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert len(api.requests) == 1


@dataclass
class Clock:
    now: datetime = datetime(2026, 12, 16, 15, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def two_keys(api: FakeApi, clock: Clock) -> AsyncIterator[GeminiClient]:
    app = web.Application()
    app.router.add_post("/{tail:.*}", api.handle)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        yield GeminiClient(
            session,
            api_keys=[API_KEY, SECOND_KEY],
            model="m",
            min_interval=0,
            max_attempts=2,
            api_root=str(server.make_url("/models")),
            sleep=api.sleep,
            now=clock,
        )


@pytest.fixture
def usage() -> GeminiUsage:
    return GeminiUsage()


@pytest.fixture
async def counted(api: FakeApi, clock: Clock, usage: GeminiUsage) -> AsyncIterator[GeminiClient]:
    app = web.Application()
    app.router.add_post("/{tail:.*}", api.handle)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        yield GeminiClient(
            session,
            api_keys=[API_KEY, SECOND_KEY],
            model="m",
            min_interval=0,
            max_attempts=2,
            api_root=str(server.make_url("/models")),
            sleep=api.sleep,
            now=clock,
            usage=usage,
        )


def keys_used(api: FakeApi) -> list[str | None]:
    return [key for _, key, _ in api.requests]


async def test_a_used_up_daily_quota_moves_to_the_next_key_at_once(
    two_keys: GeminiClient, api: FakeApi, caplog: pytest.LogCaptureFixture
) -> None:
    api.replies = [(429, DAILY_QUOTA), (200, NO_OFFERS), (200, NO_OFFERS)]

    with caplog.at_level("INFO"):
        await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA)
        await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert keys_used(api) == [API_KEY, SECOND_KEY, SECOND_KEY]  # the first is not retried
    assert api.waits == []
    assert "key 1 of 2 used up its daily quota" in caplog.text
    assert API_KEY not in caplog.text


async def test_a_used_up_key_is_tried_again_after_a_rest(
    two_keys: GeminiClient, api: FakeApi, clock: Clock
) -> None:
    """Not only at Google's midnight: billing turned on or a quota raised counts at once."""
    api.replies = [(429, DAILY_QUOTA), (200, NO_OFFERS), (200, NO_OFFERS)]
    api.replies += [(429, DAILY_QUOTA), (200, NO_OFFERS), (200, NO_OFFERS)]
    await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA)

    clock.now += gemini.KEY_REST - timedelta(seconds=1)
    await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA)
    clock.now += timedelta(seconds=1)
    await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA)  # still used up: rests again
    clock.now += gemini.KEY_REST
    await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert keys_used(api) == [API_KEY, SECOND_KEY, SECOND_KEY, API_KEY, SECOND_KEY, API_KEY]


async def test_with_every_key_used_up_it_says_until_when_and_asks_no_more(
    two_keys: GeminiClient, api: FakeApi
) -> None:
    api.replies = [(429, DAILY_QUOTA), (429, DAILY_QUOTA)]

    for _ in range(2):
        with pytest.raises(
            QuotaExhaustedError, match="used up on all 2 keys; trying again at 2026-12-16 15:30"
        ):
            await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert keys_used(api) == [API_KEY, SECOND_KEY]


async def test_moving_to_the_next_key_uses_up_no_attempt(
    two_keys: GeminiClient, api: FakeApi
) -> None:
    api.replies = [(429, DAILY_QUOTA), (503, HIGH_DEMAND), (200, NO_OFFERS)]

    assert await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA) == {"offers": []}

    assert keys_used(api) == [API_KEY, SECOND_KEY, SECOND_KEY]  # two attempts with the second


async def test_a_per_minute_limit_waits_with_the_same_key(
    two_keys: GeminiClient, api: FakeApi
) -> None:
    api.replies = [
        (429, quota_error("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "7s")),
        (200, NO_OFFERS),
    ]

    await two_keys.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert (keys_used(api), api.waits) == ([API_KEY, API_KEY], [7.0])


async def test_overloaded_through_every_attempt_it_says_gemini_is_busy(
    client: GeminiClient, api: FakeApi
) -> None:
    api.replies = [(503, HIGH_DEMAND)] * MAX_ATTEMPTS

    with pytest.raises(ModelBusyError, match="503"):
        await client.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert len(api.requests) == MAX_ATTEMPTS


async def test_a_refused_request_is_reported_without_the_key(
    client: GeminiClient, api: FakeApi
) -> None:
    api.replies = [
        (
            400,
            {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid."}},
        )
    ]

    with pytest.raises(ExtractionError) as error:
        await client.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert str(error.value) == "Gemini answered HTTP 400 INVALID_ARGUMENT: API key not valid."
    assert not isinstance(error.value, ModelBusyError)  # ours to fix: an alert is due
    assert API_KEY not in str(error.value)
    assert len(api.requests) == 1


async def test_a_key_named_in_googles_message_is_blanked(
    client: GeminiClient, api: FakeApi
) -> None:
    suspended = f"Permission denied: Consumer 'api_key:{API_KEY}' has been suspended. " * 9
    api.replies = [
        (403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": suspended}})
    ]

    with pytest.raises(ExtractionError) as error:
        await client.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert "api_key:[key]" in str(error.value)
    assert API_KEY[:4] not in str(error.value)


def test_an_unknown_key_named_in_a_message_is_blanked_too() -> None:
    data = {
        "error": {"status": "PERMISSION_DENIED", "message": "Consumer 'api_key:AIzaOther' gone"}
    }

    assert describe_error(403, data) == (
        "Gemini answered HTTP 403 PERMISSION_DENIED: Consumer 'api_key:[key]' gone"
    )


async def test_a_redirect_is_not_followed(api: FakeApi) -> None:
    """Following it would send the key header to wherever it points."""
    elsewhere: list[str] = []

    async def redirect(request: web.Request) -> web.Response:
        raise web.HTTPFound("/stolen")

    async def stolen(request: web.Request) -> web.Response:
        elsewhere.append(request.headers.get("x-goog-api-key", ""))
        return web.json_response(NO_OFFERS)

    app = web.Application()
    app.router.add_post("/stolen", stolen)
    app.router.add_post("/{tail:.*}", redirect)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        client = GeminiClient(
            session,
            api_keys=[API_KEY],
            model="m",
            min_interval=0,
            api_root=str(server.make_url("/models")),
            sleep=api.sleep,
        )
        with pytest.raises(ExtractionError, match="302"):
            await client.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert elsewhere == []


async def test_an_answer_cut_short_is_an_error(client: GeminiClient, api: FakeApi) -> None:
    api.replies = [(200, answer({"offers": []}, finish_reason="MAX_TOKENS"))]

    with pytest.raises(ExtractionError, match="MAX_TOKENS"):
        await client.generate([{"text": "hi"}], OFFERS_SCHEMA)


async def test_the_bot_gives_up_sooner(api: FakeApi) -> None:
    app = web.Application()
    app.router.add_post("/{tail:.*}", api.handle)
    api.replies = [(503, HIGH_DEMAND)] * 2
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        impatient = GeminiClient(
            session,
            api_keys=[API_KEY],
            model="m",
            min_interval=0,
            max_attempts=2,
            api_root=str(server.make_url("/models")),
            sleep=api.sleep,
        )
        with pytest.raises(ExtractionError, match="503"):
            await impatient.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert len(api.requests) == 2


async def test_the_bot_gives_up_rather_than_wait_long_to_try_again(api: FakeApi) -> None:
    app = web.Application()
    app.router.add_post("/{tail:.*}", api.handle)
    api.replies = [
        (429, quota_error("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "58s")),
    ]
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        impatient = GeminiClient(
            session,
            api_keys=[API_KEY],
            model="m",
            min_interval=0,
            max_attempts=2,
            max_retry_delay=10,
            api_root=str(server.make_url("/models")),
            sleep=api.sleep,
        )
        with pytest.raises(ModelBusyError, match="429"):
            await impatient.generate([{"text": "hi"}], OFFERS_SCHEMA)

    assert (len(api.requests), api.waits) == (1, [])


async def test_nobody_waits_behind_someone_elses_wait_to_try_again(
    client: GeminiClient, api: FakeApi
) -> None:
    api.replies = [(503, HIGH_DEMAND), (200, NO_OFFERS), (200, NO_OFFERS)]

    await asyncio.gather(
        client.generate([{"text": "first"}], OFFERS_SCHEMA),
        client.generate([{"text": "second"}], OFFERS_SCHEMA),
    )

    sent = [body["contents"][0]["parts"][0]["text"] for _, _, body in api.requests]
    assert sent == ["first", "second", "first"]


async def test_requests_made_at_once_are_spaced_too(api: FakeApi) -> None:
    app = web.Application()
    app.router.add_post("/{tail:.*}", api.handle)
    api.replies = [(200, NO_OFFERS), (200, NO_OFFERS)]
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        spaced = GeminiClient(
            session,
            api_keys=[API_KEY],
            model="m",
            min_interval=4.0,
            api_root=str(server.make_url("/models")),
            sleep=api.sleep,
        )
        await asyncio.gather(
            spaced.generate([{"text": "1"}], OFFERS_SCHEMA),
            spaced.generate([{"text": "2"}], OFFERS_SCHEMA),
        )

    [wait] = api.waits
    assert 3.0 < wait <= 4.0


async def test_requests_are_spaced_by_the_minimum_interval(api: FakeApi) -> None:
    app = web.Application()
    app.router.add_post("/{tail:.*}", api.handle)
    api.replies = [(200, NO_OFFERS), (200, NO_OFFERS)]
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        spaced = GeminiClient(
            session,
            api_keys=[API_KEY],
            model="m",
            min_interval=4.0,
            api_root=str(server.make_url("/models")),
            sleep=api.sleep,
        )
        await spaced.generate([{"text": "1"}], OFFERS_SCHEMA)
        await spaced.generate([{"text": "2"}], OFFERS_SCHEMA)

    [wait] = api.waits
    assert 3.0 < wait <= 4.0


async def test_the_extractor_sends_each_page_labelled_and_reads_the_offers(
    client: GeminiClient, api: FakeApi
) -> None:
    api.replies = [
        (
            200,
            answer(
                {
                    "offers": [
                        {
                            "page": 4,
                            "product": "Masło Ekstra 200 g",
                            "price": "2,99",
                            "regular_price": "5,99",
                            "promo": "50% TANIEJ",
                            "conditions": "z kartą Moja Biedronka, przy zakupie 3 szt.",
                            "valid_from": "2026-12-15",
                            "valid_until": "2026-12-17",
                            "category": "food",
                        }
                    ]
                }
            ),
        )
    ]
    leaflet = LeafletRef(
        store=Store.BIEDRONKA,
        source_id="b",
        title="Biedronkowe oszczędności",
        url="https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/biedronka/b",
        valid_from=date(2026, 12, 14),
        valid_until=date(2026, 12, 19),
    )
    pages = [
        PageImage(number=3, mime_type="image/webp", data=b"three"),
        PageImage(number=4, mime_type="image/webp", data=b"four"),
    ]

    [draft] = await GeminiOfferExtractor(client).extract(leaflet, pages)

    [(_, _, body)] = api.requests
    parts = body["contents"][0]["parts"]
    assert "Biedronka leaflet" in parts[0]["text"]
    assert "2026-12-14 to 2026-12-19" in parts[0]["text"]
    assert [part.get("text") for part in parts[1::2]] == ["Page 3:", "Page 4:"]
    assert base64.b64decode(parts[4]["inline_data"]["data"]) == b"four"
    assert draft.price_grosze == 299
    assert draft.regular_price_grosze == 599
    assert (draft.valid_from, draft.valid_until) == (date(2026, 12, 15), date(2026, 12, 17))
    assert draft.page == 4


@pytest.mark.parametrize(
    ("printed", "grosze"),
    [
        ("3,99", 399),
        ("1,99 zł", 199),
        ("399,-", 39900),
        ("399,-*", 39900),
        ("399", 39900),
        ("1 299,00", 129900),
        ("12.9", 1290),
        ("14,95 zł/kg", 1495),
        ("0,01", 1),
        ("0", None),
        ("-20 zł", None),
        ("2+1", None),
        ("", None),
        (None, None),
        (3.99, None),
    ],
)
def test_prices_as_leaflets_print_them(printed: object, grosze: int | None) -> None:
    assert parse_price(printed) == grosze


def test_malformed_rows_are_dropped_and_misread_fields_cleared() -> None:
    data = {
        "offers": [
            "not an offer",
            {"page": 1, "price": "1,99"},
            {"page": 9, "product": "Kawa", "price": "x", "promo": "  ", "valid_from": "15.12"},
        ]
    }

    [draft] = offer_drafts(data, [1, 2])

    assert draft.product == "Kawa"
    assert draft.page == 1  # not one of the pages sent
    assert (draft.price_grosze, draft.promo, draft.valid_from) == (None, None, None)


def test_an_answer_without_an_offers_list_is_an_error() -> None:
    with pytest.raises(ExtractionError):
        offer_drafts({"items": []}, [1])


# --- Matching list items with offers ---

LEAFLET = Leaflet.create(
    store=Store.LIDL,
    source_id="l1",
    title="Leaflet",
    source_url="https://www.gazetkowo.pl/x",
    valid_from=date(2026, 12, 14),
    valid_until=date(2026, 12, 20),
    now=datetime(2026, 12, 15, tzinfo=UTC),
)


def list_items(*titles: str) -> list[ListItem]:
    list_id = uuid4()
    return [
        ListItem.create(
            list_id=list_id, title=t, position=n, now=datetime(2026, 12, 15, tzinfo=UTC)
        )
        for n, t in enumerate(titles, start=1)
    ]


def offers(*products: str) -> list[Offer]:
    return [
        Offer.create(
            leaflet=LEAFLET,
            product=product,
            price_grosze=None if product.startswith("Masło") else 279,
            regular_price_grosze=None,
            promo="1+1 gratis" if product.startswith("Masło") else None,
            conditions=None,
            valid_from=None,
            valid_until=None,
            page=1,
        )
        for product in products
    ]


async def test_search_words_are_asked_for_numbered_titles_and_folded(
    client: GeminiClient, api: FakeApi
) -> None:
    api.replies = [
        (200, answer({"items": [{"item": 0, "words": ["Mleko", "MLEKO", "Mleczko"]}]})),
    ]

    words = await GeminiItemMatcher(client).search_words(["молоко", "Chleb"])

    assert words == {"молоко": ["mleko", "mleczko"], "Chleb": []}  # Chleb was left out
    [(_, _, body)] = api.requests
    assert "0: молоко\n1: Chleb" in body["contents"][0]["parts"][0]["text"]


async def test_no_titles_ask_nothing(client: GeminiClient, api: FakeApi) -> None:
    assert await GeminiItemMatcher(client).search_words([]) == {}
    assert api.requests == []


def test_short_overlong_and_surplus_search_words_are_dropped() -> None:
    data = {
        "items": [
            {"item": 0, "words": ["ml", "Masło", 7, "x" * 41, "masło", "1 l", "3,2%", "500"]},
            {"item": 1, "words": [f"word{n}" for n in range(7)]},
            {"item": 2, "words": ["ok"]},
            {"item": 9, "words": ["mleko"]},
            {"item": True, "words": ["mleko"]},
            {"item": 0},
            "not a row",
        ]
    }

    words = search_words_answer(data, ["masło", "many", "short"])

    assert words == {
        "masło": ["maslo"],
        "many": ["word0", "word1", "word2", "word3", "word4"],
        "short": [],  # answered with nothing worth keeping: cached as such
    }


def test_an_answer_without_an_items_list_is_an_error() -> None:
    with pytest.raises(ExtractionError):
        search_words_answer({"matches": []}, ["Mleko"])


async def test_each_item_is_sent_with_its_own_candidates_numbered_through_the_request(
    client: GeminiClient, api: FakeApi
) -> None:
    milk, butter_item = list_items("молоко", "masło")
    uht, fresh, butter = offers("Mleko UHT 1 l", "Mleko świeże", "Masło 200 g")
    api.replies = [
        (200, answer({"matches": [{"item": 0, "offers": [1]}, {"item": 1, "offers": [2]}]}))
    ]

    found = await GeminiItemMatcher(client).match([(milk, [uht, fresh]), (butter_item, [butter])])

    assert found == {milk.id: [fresh.id], butter_item.id: [butter.id]}
    [(_, _, body)] = api.requests
    prompt = body["contents"][0]["parts"][0]["text"]
    assert (
        "Item 0: молоко\n  0: Mleko UHT 1 l | 2.79 zł\n  1: Mleko świeże | 2.79 zł\n"
        "Item 1: masło\n  2: Masło 200 g | 1+1 gratis"
    ) in prompt


async def test_many_candidates_are_sent_in_parts_never_splitting_an_item(
    client: GeminiClient, api: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gemini, "MAX_OFFERS_PER_MATCH", 3)
    milk, butter_item, bread = list_items("Mleko", "Masło", "Chleb")
    uht, fresh, butter, rye = offers("Mleko UHT", "Mleko świeże", "Masło", "Chleb żytni")
    api.replies = [
        (200, answer({"matches": [{"item": 0, "offers": [0]}, {"item": 1, "offers": [2]}]})),
        (200, answer({"matches": [{"item": 0, "offers": [0]}]})),
    ]

    found = await GeminiItemMatcher(client).match(
        [(milk, [uht, fresh]), (butter_item, [butter]), (bread, [rye])]
    )

    assert found == {milk.id: [uht.id], butter_item.id: [butter.id], bread.id: [rye.id]}
    second = api.requests[1][2]["contents"][0]["parts"][0]["text"]
    assert "Item 0: Chleb\n  0: Chleb żytni" in second


def test_numbers_not_given_under_that_item_are_dropped() -> None:
    milk, bread = list_items("Mleko", "Chleb")
    uht, fresh, rye = offers("Mleko UHT", "Mleko świeże", "Chleb żytni")
    data = {
        "matches": [
            {"item": 0, "offers": [1, 1, 2, 7, -1, True, "0"]},  # 2 is under Chleb
            {"item": 5, "offers": [0]},
            {"item": True, "offers": [0]},
            {"item": 1, "offers": []},
            {"item": 1},
            "not a match",
        ]
    }

    assert item_matches(data, [(milk, [uht, fresh]), (bread, [rye])]) == {milk.id: [fresh.id]}


def test_an_answer_without_a_matches_list_is_an_error() -> None:
    with pytest.raises(ExtractionError):
        item_matches({"offers": []}, [(list_items("Mleko")[0], offers("Mleko"))])


async def test_usage_counts_answered_requests_and_used_up_keys_by_number(
    counted: GeminiClient, api: FakeApi, clock: Clock, usage: GeminiUsage
) -> None:
    assert usage.counted() is None
    api.replies = [(429, DAILY_QUOTA), (200, NO_OFFERS), (503, HIGH_DEMAND), (200, NO_OFFERS)]

    await counted.generate([{"text": "hi"}], OFFERS_SCHEMA)
    await counted.generate([{"text": "hi"}], OFFERS_SCHEMA)

    # 15:00 UTC is 07:00 in California: still 16 December there.
    assert usage.counted() == ModelUsage(
        day=date(2026, 12, 16), requests={1: 1, 2: 3}, used_up={1: clock.now}
    )


def test_usage_starts_again_each_quota_day() -> None:
    usage = GeminiUsage()
    usage.request(1, datetime(2026, 12, 17, 7, 59, tzinfo=UTC))  # 16 December in California
    usage.used_up(1, datetime(2026, 12, 17, 7, 59, tzinfo=UTC))

    usage.request(2, datetime(2026, 12, 17, 8, 0, tzinfo=UTC))

    assert usage.counted() == ModelUsage(day=date(2026, 12, 17), requests={2: 1}, used_up={})
