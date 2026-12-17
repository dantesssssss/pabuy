"""Google's Gemini API over plain REST: reading grocery offers from leaflet pages, and
matching shopping list items with offers.

The free tier answers "503 high demand" now and then and limits requests per minute and
per day. Requests are therefore spaced (``min_interval``) and retried with backoff. A key
whose daily quota is used up rests for a while and the next key is used; with none left,
``QuotaExhaustedError`` stops the import until tomorrow.

API keys travel only in the ``x-goog-api-key`` header; no message or log contains one.
"""

import asyncio
import base64
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, TypeGuard
from uuid import UUID

import aiohttp

from checklist_bot.application.interfaces.deals import (
    ExtractionError,
    LeafletRef,
    ModelBusyError,
    OfferDraft,
    PageImage,
    QuotaExhaustedError,
)
from checklist_bot.application.read_models import ModelUsage
from checklist_bot.domain.entities import ListItem, Offer
from checklist_bot.domain.entities.deal_run import model_quota_day
from checklist_bot.domain.entities.deals import fold

logger = logging.getLogger(__name__)

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"
# The free tier answers "high demand" (503) in spikes that outlasted 5 tries (75 s of waiting)
# on 2026-12-15; 8 tries wait up to about 6.5 minutes.
MAX_ATTEMPTS = 8
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_DELAY_SECONDS = 120.0
# How long a key whose daily quota is used up rests before it is tried again. Not until
# Google starts the next day's quota (midnight Pacific time): a 429 sent just before then
# would bench the new quota for a day, and billing turned on or a quota raised counts at
# once. A refused request costs no quota.
KEY_REST = timedelta(minutes=30)

OFFERS_PROMPT = """You read pages of a Polish {store} leaflet (gazetka), valid {start} to {end}.
Extract every promoted grocery product: food, drinks, alcohol, household cleaning products,
hygiene and cosmetics, baby products, pet food.
Skip everything else: electronics, tools, appliances, kitchenware, clothing, shoes, toys,
furniture, decorations, garden, gift sets that are not groceries.

For each offer give:
- product: as printed, with brand, name and size or weight.
- price: what the shopper pays for one unit under the offer, as printed, e.g. "3,99".
  null if no price is printed (e.g. only "-30%").
- regular_price: the crossed-out or regular price if printed, else null.
- promo: the mechanism if any, e.g. "-30%", "2+1 gratis", "drugi produkt -50%", else null.
- conditions: requirements if any, e.g. "z aplikacją Lidl Plus", "z kartą Moja Biedronka",
  "przy zakupie 3 szt.", else null.
- valid_from / valid_until: YYYY-MM-DD if the page gives dates for this offer, else null.
- page: the page number written before the image.
- category: one of the listed values.
Do not invent offers. If something is unreadable, use null."""

_NULLABLE_STRING = {"type": "STRING", "nullable": True}
OFFERS_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "offers": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "page": {"type": "INTEGER"},
                    "product": {"type": "STRING"},
                    "price": _NULLABLE_STRING,
                    "regular_price": _NULLABLE_STRING,
                    "promo": _NULLABLE_STRING,
                    "conditions": _NULLABLE_STRING,
                    "valid_from": _NULLABLE_STRING,
                    "valid_until": _NULLABLE_STRING,
                    # Makes the model decide what kind of product it is, which keeps
                    # non-groceries out better than the instruction alone.
                    "category": {
                        "type": "STRING",
                        "enum": [
                            "food",
                            "drinks",
                            "alcohol",
                            "household",
                            "cosmetics",
                            "baby",
                            "pet",
                        ],
                    },
                },
                "required": ["page", "product", "category"],
            },
        }
    },
    "required": ["offers"],
}

# Candidate offers in one matching request: about 20 tokens each, so a request stays near
# 25,000 tokens. Items are split between requests, never an item's candidates.
MAX_OFFERS_PER_MATCH = 1200

# Search words kept per item name: enough for other names a product is sold under. A word
# needs letters: fewer find too much ("ml"), and sizes alone find every product of that size
# ("1 l", "500"). Longer ones are not words.
MAX_SEARCH_WORDS = 5
MIN_SEARCH_WORD_LETTERS = 3
MAX_SEARCH_WORD_LENGTH = 40

WORDS_PROMPT = """You help search the offers of Polish store leaflets for a shopping list.

The items are what a shopper wants to buy, written in any language (often Polish, \
Ukrainian, Russian or English), short or misspelt.

For each item, give up to 5 Polish search words: words, or the beginnings of words, that \
the name of such a product in a Polish leaflet contains. Cut off every ending that Polish \
changes, so all forms match: "kurczak" finds "Filet z kurczaka", "jaj" finds "Jaja" and \
"Jajka", "kaw" finds "Kawa" and "Wszystkie kawy". Add the other names the product is sold \
under: "chicken" gives "kurczak" and "filet z piersi", "toilet paper" gives "papier \
toalet". For a general item, add the kinds leaflets name without the general word: "ser \
żółty" gives "ser zolt", "gouda" and "edam". Keep a brand only if the item names one. Every \
word has at least 3 letters and finds that product, not others: not "mle" for milk. Give a \
row for every item, with no words if none fit.

Items:
{items}"""

WORDS_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "item": {"type": "INTEGER"},
                    "words": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["item", "words"],
            },
        }
    },
    "required": ["items"],
}

MATCH_PROMPT = """You match a shopping list with offers from Polish store leaflets.

The items are what a shopper wants to buy, written in any language (often Polish, \
Ukrainian, Russian or English), short or misspelt. Under each item are offers that a \
search for it found; they are in Polish.

For each item, list the offers under it that are that product, which the shopper could buy \
for that item: "молоко" or "milk" matches "Mleko UHT 3,2% 1 l", but not "Czekolada \
mleczna" or "Kawa z mlekiem". A brand, flavour or size in the item narrows it down; without \
one, every kind of that product matches. Leave out items that no offer is. Use only the \
numbers under the item.

{sections}"""

MATCH_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "matches": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "item": {"type": "INTEGER"},
                    "offers": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                },
                "required": ["item", "offers"],
            },
        }
    },
    "required": ["matches"],
}


class GeminiUsage:
    """Requests that Gemini answered in the current quota day, by key number (from 1, in
    ``GEMINI_API_KEY`` order), and when keys ran out of daily quota that day. Numbers only:
    the admin's dashboard shows them, never a key."""

    def __init__(self) -> None:
        self._day: date | None = None
        self._requests: dict[int, int] = {}
        self._used_up: dict[int, datetime] = {}

    def request(self, number: int, at: datetime) -> None:
        self._roll_over(at)
        self._requests[number] = self._requests.get(number, 0) + 1

    def used_up(self, number: int, at: datetime) -> None:
        self._roll_over(at)
        self._used_up[number] = at

    def counted(self) -> ModelUsage | None:
        """The day last counted in; None before the first request."""
        if self._day is None:
            return None
        return ModelUsage(day=self._day, requests=dict(self._requests), used_up=dict(self._used_up))

    def _roll_over(self, at: datetime) -> None:
        day = model_quota_day(at)
        if day != self._day:
            self._day = day
            self._requests.clear()
            self._used_up.clear()


class GeminiClient:
    """``generateContent`` with structured JSON output, spaced and retried."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        api_keys: Sequence[str],
        model: str,
        min_interval: float,
        max_attempts: int = MAX_ATTEMPTS,
        max_retry_delay: float = MAX_RETRY_DELAY_SECONDS,
        api_root: str = API_ROOT,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        usage: GeminiUsage | None = None,
    ) -> None:
        """``api_keys``: used in this order, each until its daily quota is used up, so a paid
        key goes last. Keys of one Google project share its quota: only keys of different
        projects add to it.

        ``max_attempts`` and ``max_retry_delay``: smaller where someone waits for the
        answer (the bot), which gives up rather than wait longer than that to try again.
        Moving to the next key is no attempt: it is tried at once.

        ``usage``: counts the requests Gemini answered, by key number."""
        if not api_keys:
            msg = "GeminiClient needs an API key"
            raise ValueError(msg)
        self._session = session
        self._keys = list(api_keys)
        # When the quota of each used-up key comes back, by its index in ``_keys``.
        self._resting: dict[int, datetime] = {}
        self._url = f"{api_root}/{model}:generateContent"
        self._min_interval = min_interval
        self._max_attempts = max_attempts
        self._max_retry_delay = max_retry_delay
        self._sleep = sleep
        self._now = now
        self._usage = usage
        self._last_request = -min_interval
        # Requests from several users go one at a time, spaced. Held only for the spacing
        # and the request: nobody waits behind someone else's wait to try again.
        self._turn = asyncio.Lock()

    async def generate(self, parts: list[dict[str, Any]], schema: dict[str, Any]) -> Any:
        """The model's JSON answer to ``parts``, shaped by ``schema``."""
        body = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": schema,
                "temperature": 0,
                # Reading prices off a page needs little reasoning; "low" was as accurate as
                # the default and many times faster.
                "thinkingConfig": {"thinkingLevel": "low"},
            },
        }
        attempt = 0
        while True:
            key = self._usable_key()
            try:
                status, data = await self._spaced_post(body, self._keys[key])
            except (aiohttp.ClientError, TimeoutError) as error:
                attempt += 1
                delay = backoff(attempt)
                if attempt == self._max_attempts or delay > self._max_retry_delay:
                    msg = f"Gemini unreachable: {type(error).__name__}"
                    raise ExtractionError(msg) from error
                logger.info(
                    "Gemini unreachable (%s); trying again in %.0f s", type(error).__name__, delay
                )
                await self._sleep(delay)
                continue
            if self._usage is not None:
                self._usage.request(key + 1, self._now())
            if status == 200:
                return answer_json(data)
            if status == 429 and is_daily_quota(data):
                self._rest(key)
                continue  # with the next key, if one is left
            attempt += 1
            error_text = describe_error(status, data, secret=self._keys[key])
            delay = retry_delay(data) or backoff(attempt)
            if status not in RETRYABLE_STATUSES:
                raise ExtractionError(error_text)
            if attempt == self._max_attempts or delay > self._max_retry_delay:
                # Google's own passing trouble ("high demand"), not ours.
                raise ModelBusyError(error_text)
            logger.info("Gemini answered HTTP %d; trying again in %.0f s", status, delay)
            await self._sleep(delay)

    def _usable_key(self) -> int:
        """The first key whose daily quota is not used up, or has come back since."""
        now = self._now()
        for key in range(len(self._keys)):
            if key not in self._resting:
                return key
            if self._resting[key] <= now:
                del self._resting[key]
                return key
        back = min(self._resting.values())
        on = f" on all {len(self._keys)} keys" if len(self._keys) > 1 else ""
        msg = f"Gemini's daily quota is used up{on}; trying again at {back:%Y-%m-%d %H:%M} UTC"
        raise QuotaExhaustedError(msg)

    def _rest(self, key: int) -> None:
        now = self._now()
        if self._usage is not None:
            self._usage.used_up(key + 1, now)
        back = now + KEY_REST
        self._resting[key] = back
        if len(self._keys) > 1:
            # By number, never the key itself.
            logger.info(
                "Gemini key %d of %d used up its daily quota; trying it again at %s UTC",
                key + 1,
                len(self._keys),
                f"{back:%H:%M}",
            )

    async def _spaced_post(self, body: dict[str, Any], key: str) -> tuple[int, Any]:
        async with self._turn:
            wait = self._last_request + self._min_interval - time.monotonic()
            if wait > 0:
                await self._sleep(wait)
            return await self._post(body, key)

    async def _post(self, body: dict[str, Any], key: str) -> tuple[int, Any]:
        try:
            # No redirects: one would take the key header along to wherever it points.
            async with self._session.post(
                self._url,
                json=body,
                headers={"x-goog-api-key": key},
                allow_redirects=False,
            ) as response:
                body_bytes = await response.read()
        finally:
            self._last_request = time.monotonic()
        try:
            return response.status, json.loads(body_bytes)
        except ValueError:
            # Not Google's JSON: a proxy's error page, say. Its status alone decides.
            return response.status, None


class GeminiOfferExtractor:
    """``OfferExtractor``: one request for a few pages of a leaflet."""

    def __init__(self, client: GeminiClient) -> None:
        self._client = client

    async def extract(self, leaflet: LeafletRef, pages: Sequence[PageImage]) -> list[OfferDraft]:
        prompt = OFFERS_PROMPT.format(
            store=leaflet.store.value.title(),
            start=leaflet.valid_from.isoformat(),
            end=leaflet.valid_until.isoformat(),
        )
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for page in pages:
            parts.append({"text": f"Page {page.number}:"})
            parts.append(
                {
                    "inline_data": {
                        "mime_type": page.mime_type,
                        "data": base64.b64encode(page.data).decode("ascii"),
                    }
                }
            )
        data = await self._client.generate(parts, OFFERS_SCHEMA)
        return offer_drafts(data, [page.number for page in pages])


class GeminiItemMatcher:
    """``ItemMatcher``: one request for the search words of a batch of item names, and one
    per batch of items with their candidate offers."""

    def __init__(self, client: GeminiClient) -> None:
        self._client = client

    async def search_words(self, titles: Sequence[str]) -> dict[str, list[str]]:
        if not titles:
            return {}
        listed = "\n".join(f"{n}: {title}" for n, title in enumerate(titles))
        data = await self._client.generate(
            [{"text": WORDS_PROMPT.format(items=listed)}], WORDS_SCHEMA
        )
        return search_words_answer(data, titles)

    async def match(
        self, candidates: Sequence[tuple[ListItem, Sequence[Offer]]]
    ) -> dict[UUID, list[UUID]]:
        found: dict[UUID, list[UUID]] = {}
        for part in _parts(candidates):
            prompt = MATCH_PROMPT.format(sections=_sections(part))
            data = await self._client.generate([{"text": prompt}], MATCH_SCHEMA)
            for item_id, offer_ids in item_matches(data, part).items():
                found.setdefault(item_id, []).extend(offer_ids)
        return found


def search_words_answer(data: Any, titles: Sequence[str]) -> dict[str, list[str]]:
    """The model's search words by title: folded, without those of under three letters or
    overlong ones, at most ``MAX_SEARCH_WORDS``. Every title gets an entry: one the answer
    has no row for gets none, like one whose words were all dropped. Asking again would ask
    every time, for a title the model finds no words for."""
    rows = data.get("items") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        msg = "Gemini's answer has no items list"
        raise ExtractionError(msg)
    found: dict[str, list[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        item, words = row.get("item"), row.get("words")
        if not _index(item, len(titles)) or not isinstance(words, list):
            continue
        folded = (fold(word) for word in words if isinstance(word, str))
        kept = dict.fromkeys(
            w
            for w in folded
            if len(w) <= MAX_SEARCH_WORD_LENGTH
            and sum(ch.isalpha() for ch in w) >= MIN_SEARCH_WORD_LETTERS
        )
        found[titles[item]] = list(kept)[:MAX_SEARCH_WORDS]
    return {title: found.get(title, []) for title in titles}


def item_matches(
    data: Any, part: Sequence[tuple[ListItem, Sequence[Offer]]]
) -> dict[UUID, list[UUID]]:
    """The model's numbered answer as IDs. Numbers it was not given under that very item are
    dropped, so a confused answer can only match too little, never an offer that its search
    did not find for the item."""
    rows = data.get("matches") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        msg = "Gemini's answer has no matches list"
        raise ExtractionError(msg)
    numbered = [(n, offer) for n, (_, offers) in enumerate(part) for offer in offers]
    found: dict[UUID, list[UUID]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        item, numbers = row.get("item"), row.get("offers")
        if not _index(item, len(part)) or not isinstance(numbers, list):
            continue
        offer_ids = [
            numbered[n][1].id
            for n in numbers
            if _index(n, len(numbered)) and numbered[n][0] == item
        ]
        if offer_ids:
            ids = found.setdefault(part[item][0].id, [])
            ids.extend(i for i in offer_ids if i not in ids)
    return found


def _parts(
    candidates: Sequence[tuple[ListItem, Sequence[Offer]]],
) -> list[list[tuple[ListItem, Sequence[Offer]]]]:
    """Items in requests of at most ``MAX_OFFERS_PER_MATCH`` candidates; an item with more
    goes alone."""
    parts: list[list[tuple[ListItem, Sequence[Offer]]]] = []
    size = 0
    for section in candidates:
        if not parts or size + len(section[1]) > MAX_OFFERS_PER_MATCH:
            parts.append([])
            size = 0
        parts[-1].append(section)
        size += len(section[1])
    return parts


def _index(value: object, size: int) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value < size


def _sections(part: Sequence[tuple[ListItem, Sequence[Offer]]]) -> str:
    """Each item with its candidates, numbered through the whole request:
    "Item 0: молоко", then "  0: Mleko UHT 1 l | 2.79 zł" and so on."""
    lines = []
    number = 0
    for n, (item, offers) in enumerate(part):
        lines.append(f"Item {n}: {item.title}")
        for offer in offers:
            deal = f"{offer.price_grosze / 100:.2f} zł" if offer.price_grosze else offer.promo or ""
            lines.append(f"  {number}: {offer.product} | {deal}")
            number += 1
    return "\n".join(lines)


def offer_drafts(data: Any, page_numbers: Sequence[int]) -> list[OfferDraft]:
    """The answer's offers as drafts. Malformed rows are dropped, not trusted."""
    rows = data.get("offers") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        msg = "Gemini's answer has no offers list"
        raise ExtractionError(msg)
    drafts: list[OfferDraft] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("product"), str):
            continue
        page = row.get("page")
        drafts.append(
            OfferDraft(
                product=row["product"],
                price_grosze=parse_price(row.get("price")),
                regular_price_grosze=parse_price(row.get("regular_price")),
                promo=_text(row.get("promo")),
                conditions=_text(row.get("conditions")),
                valid_from=_date(row.get("valid_from")),
                valid_until=_date(row.get("valid_until")),
                # A page the request did not contain is a misread; credit the first one.
                page=page if isinstance(page, int) and page in page_numbers else page_numbers[0],
            )
        )
    return drafts


_PRICE = re.compile(r"\d+(?:\.\d{1,2})?")
_KEY_MENTION = re.compile(r"api_key:[^\s'\"]+")


def parse_price(text: object) -> int | None:
    """Grosze from a price as Polish leaflets print it: "3,99", "1 299,00 zł", "399,-*".

    A unit after a slash ("14,95 zł/kg") is dropped: the price is per kilogram or litre.
    """
    if not isinstance(text, str):
        return None
    cleaned = re.sub(r"\s|zł|pln", "", text.lower().split("/", 1)[0]).rstrip("*")
    cleaned = cleaned.removesuffix(",-").removesuffix(".-").replace(",", ".")
    if not _PRICE.fullmatch(cleaned):
        return None
    try:
        grosze = int(Decimal(cleaned) * 100)
    except InvalidOperation:
        return None
    return grosze if grosze > 0 else None


def answer_json(data: Any) -> Any:
    """The JSON the model wrote, or ``ExtractionError`` if it stopped short or was blocked."""
    try:
        candidate = data["candidates"][0]
        reason = candidate.get("finishReason", "STOP")
        text = "".join(part.get("text", "") for part in candidate["content"]["parts"])
    except (KeyError, IndexError, TypeError, AttributeError) as error:
        blocked = data.get("promptFeedback", {}) if isinstance(data, dict) else {}
        msg = f"Gemini gave no answer ({blocked.get('blockReason', 'empty response')})"
        raise ExtractionError(msg) from error
    if reason != "STOP":
        msg = f"Gemini stopped early: {reason}"
        raise ExtractionError(msg)
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        msg = "Gemini's answer is not valid JSON"
        raise ExtractionError(msg) from error


def is_daily_quota(data: Any) -> bool:
    """Whether a 429 is about the daily quota (wait until tomorrow), not the per-minute one."""
    for detail in _error(data).get("details") or []:
        for violation in (detail.get("violations") or []) if isinstance(detail, dict) else []:
            if isinstance(violation, dict) and "PerDay" in str(violation.get("quotaId", "")):
                return True
    return False


def retry_delay(data: Any) -> float | None:
    """The wait the error asks for ("RetryInfo", e.g. "34s"), capped; None if it asks none."""
    for detail in _error(data).get("details") or []:
        delay = detail.get("retryDelay") if isinstance(detail, dict) else None
        if isinstance(delay, str) and (match := re.fullmatch(r"(\d+(?:\.\d+)?)s", delay)):
            return min(float(match.group(1)), MAX_RETRY_DELAY_SECONDS)
    return None


def backoff(attempt: int) -> float:
    """5, 10, 20, 40 seconds: the free tier's "high demand" spells pass within a minute."""
    return min(5.0 * float(2 ** (attempt - 1)), MAX_RETRY_DELAY_SECONDS)


def describe_error(status: int, data: Any, *, secret: str = "") -> str:
    """The error for logs and alerts: status and Google's message, never the request.

    Google's message names the key in a few cases ("Consumer 'api_key:…' has been
    suspended"); it is blanked before the message is cut short, so no part of it remains.
    """
    error = _error(data)
    message = str(error.get("message", ""))
    if secret:
        message = message.replace(secret, "[key]")
    message = _KEY_MENTION.sub("api_key:[key]", message)[:200]
    return f"Gemini answered HTTP {status} {error.get('status', '')}: {message}".rstrip(": ")


def _error(data: Any) -> dict[str, Any]:
    error = data.get("error") if isinstance(data, dict) else None
    return error if isinstance(error, dict) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None
