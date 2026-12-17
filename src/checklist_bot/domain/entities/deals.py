"""Deal search: store leaflets, the grocery offers read from them, and finding offers by
search words.

Leaflets come from an outside source and their offers are read by an AI model, so nothing
here is user input but none of it is trusted either: texts are normalised and cut to the
column sizes, and dates that make no sense fall back to the leaflet's own.
"""

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Self
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from checklist_bot.domain.entities.text import normalize_text
from checklist_bot.domain.enums import Store
from checklist_bot.domain.exceptions import InvalidLeafletDataError

# Leaflet dates are Polish calendar dates, not UTC instants.
STORE_TIMEZONE = ZoneInfo("Europe/Warsaw")

MAX_LEAFLET_TITLE_LENGTH = 200
MAX_SOURCE_URL_LENGTH = 500
MAX_PRODUCT_LENGTH = 200
MAX_OFFER_DETAIL_LENGTH = 200
# 100 000 zł. Anything dearer is a misread, not a grocery.
MAX_PRICE_GROSZE = 10_000_000
# An offer may run a little past its leaflet (a week's milk price in a three-day leaflet).
# Dates further off are misread, usually the year, and the leaflet's dates replace them.
MAX_OFFER_DATE_DRIFT = timedelta(days=31)
# Members hear of new deals from noon in Poland, not first thing in the morning: the daily
# job's morning run leaves its news to the one at noon.
DEAL_NOTICES_FROM = time(12)


def store_date(now: datetime) -> date:
    """Today's date in Poland at ``now``, for comparing with leaflet dates."""
    return now.astimezone(STORE_TIMEZONE).date()


def deal_notices_due(now: datetime) -> bool:
    """Whether members may be told about new deals at ``now``: from noon in Poland."""
    return now.astimezone(STORE_TIMEZONE).time() >= DEAL_NOTICES_FROM


@dataclass(slots=True, kw_only=True)
class Leaflet:
    id: UUID
    store: Store
    # The leaflet's ID at the source, so the same leaflet is never imported twice.
    source_id: str
    title: str
    source_url: str
    valid_from: date
    valid_until: date
    imported_at: datetime
    # When offers were last added: lists matched before then are matched again.
    updated_at: datetime
    # Pages read so far, from the first. An import that stops part-way (the AI model's daily
    # quota, a failure) goes on after them next time.
    pages_read: int = 0
    # Every page read, or the rest skipped (no groceries): the leaflet is not read again.
    finished: bool = False

    def read_through(self, page: int, *, now: datetime) -> None:
        """Record that the pages up to ``page`` have been read, and their offers added."""
        if page < self.pages_read:
            msg = f"Leaflet {self.source_id} was already read past page {page}."
            raise InvalidLeafletDataError(msg)
        self.pages_read = page
        self.updated_at = now

    def finish(self) -> None:
        self.finished = True

    @classmethod
    def create(
        cls,
        *,
        store: Store,
        source_id: str,
        title: str,
        source_url: str,
        valid_from: date,
        valid_until: date,
        now: datetime,
    ) -> Self:
        if valid_from > valid_until:
            msg = f"Leaflet {source_id} ends before it starts."
            raise InvalidLeafletDataError(msg)
        if not source_id or len(source_url) > MAX_SOURCE_URL_LENGTH:
            raise InvalidLeafletDataError
        return cls(
            id=uuid4(),
            store=store,
            source_id=source_id,
            title=_cut(normalize_text(title), MAX_LEAFLET_TITLE_LENGTH),
            source_url=source_url,
            valid_from=valid_from,
            valid_until=valid_until,
            imported_at=now,
            updated_at=now,
        )


@dataclass(slots=True, kw_only=True)
class Offer:
    """One promoted product in a leaflet.

    ``price_grosze`` is what the shopper pays for one unit under the offer, which may need
    ``conditions`` (an app, buying three). Offers such as "1+1 gratis" have only ``promo``.
    """

    id: UUID
    leaflet_id: UUID
    store: Store
    product: str
    price_grosze: int | None
    regular_price_grosze: int | None
    promo: str | None
    conditions: str | None
    valid_from: date
    valid_until: date
    page: int

    @classmethod
    def create(
        cls,
        *,
        leaflet: Leaflet,
        product: str,
        price_grosze: int | None,
        regular_price_grosze: int | None,
        promo: str | None,
        conditions: str | None,
        valid_from: date | None,
        valid_until: date | None,
        page: int,
    ) -> Self:
        """Build an offer of ``leaflet``, or raise ``InvalidLeafletDataError``."""
        name = _cut(normalize_text(product), MAX_PRODUCT_LENGTH)
        if not name:
            raise InvalidLeafletDataError("An offer needs a product name.")
        price = _valid_price(price_grosze)
        promo_text = _optional_text(promo)
        if price is None and promo_text is None:
            raise InvalidLeafletDataError("An offer needs a price or a promotion.")
        if page < 1:
            raise InvalidLeafletDataError("Pages are counted from 1.")
        start, end = _offer_dates(leaflet, valid_from, valid_until)
        return cls(
            id=uuid4(),
            leaflet_id=leaflet.id,
            store=leaflet.store,
            product=name,
            price_grosze=price,
            regular_price_grosze=_valid_price(regular_price_grosze),
            promo=promo_text,
            conditions=_optional_text(conditions),
            valid_from=start,
            valid_until=end,
            page=page,
        )

    @property
    def duplicate_key(self) -> tuple[object, ...]:
        """Equal for the same offer printed twice in a leaflet (a cover teaser, then inside)."""
        return (
            self.product.casefold(),
            self.price_grosze,
            (self.promo or "").casefold(),
            self.valid_from,
            self.valid_until,
        )

    def runs_on(self, day: date) -> bool:
        return self.valid_from <= day <= self.valid_until


def cheapest_first(offers: Iterable[Offer]) -> list[Offer]:
    """Offers with a price by price, then those with only a promotion (\"1+1 gratis\")."""
    return sorted(
        offers,
        key=lambda offer: (offer.price_grosze is None, offer.price_grosze or 0, offer.product),
    )


def fold(text: str) -> str:
    """Text as search compares it: lower case, without diacritics, letters and digits only.

    "ŁACIATE Masło 3,2%" becomes "laciate maslo 3 2", so a search word matches however a
    leaflet spells, accents or capitalises a product.
    """
    # Symbols become spaces before decomposing, which would spell "™" as "TM" and stick it to
    # the word before. Casefolded after, so that what decomposing makes is lowered too, and
    # "Ł" is "ł", which has no decomposition to strip.
    spaced = "".join(ch if ch.isalnum() else " " for ch in text)
    decomposed = unicodedata.normalize("NFKD", spaced).casefold().replace("ł", "l")
    kept = (ch if ch.isalnum() else " " for ch in decomposed if not unicodedata.combining(ch))
    return " ".join("".join(kept).split())


class OfferSearch:
    """Finds offers by search words, without the AI model: each part of a search word starts
    a word of an offer's product name, in a row. So "ser" finds "Serek wiejski" but not
    "Deser", "kurczak" finds "Filet z kurczaka", and "pomidor krojon" finds "Pomidory
    krojone" but not "Pomidory w kawałkach, krojone". Each product name is folded once."""

    def __init__(self, offers: Iterable[Offer]) -> None:
        self._offers: list[tuple[str, list[str], Offer]] = []
        for offer in offers:
            folded = fold(offer.product)
            self._offers.append((f" {folded}", folded.split(), offer))

    def find(self, words: Iterable[str]) -> list[tuple[Offer, int]]:
        """The offers found, each with the length of the longest word that found it: the
        longer, the more specific ("ser zolty" finds fewer offers than "ser")."""
        needles = {tuple(folded.split()) for folded in map(fold, words) if folded}
        found: list[tuple[Offer, int]] = []
        for text, product_words, offer in self._offers:
            # The substring check is quick and rules out most offers before the word check.
            lengths = [
                len(" ".join(parts))
                for parts in needles
                if f" {parts[0]}" in text and _start_words(product_words, parts)
            ]
            if lengths:
                found.append((offer, max(lengths)))
        return found


def _start_words(words: list[str], parts: tuple[str, ...]) -> bool:
    """Whether ``parts`` start as many of ``words`` in a row."""
    return any(
        all(words[start + n].startswith(part) for n, part in enumerate(parts))
        for start in range(len(words) - len(parts) + 1)
    )


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _optional_text(text: str | None) -> str | None:
    normalized = normalize_text(text or "")
    return _cut(normalized, MAX_OFFER_DETAIL_LENGTH) if normalized else None


def _valid_price(grosze: int | None) -> int | None:
    """``None`` for no price, and for an impossible one (zero, negative, absurdly high)."""
    if grosze is None or not 0 < grosze <= MAX_PRICE_GROSZE:
        return None
    return grosze


def _offer_dates(leaflet: Leaflet, start: date | None, end: date | None) -> tuple[date, date]:
    """The offer's own dates when given and plausible, otherwise the leaflet's."""
    start = start or leaflet.valid_from
    end = end or leaflet.valid_until
    plausible = (
        start <= end
        and leaflet.valid_from - MAX_OFFER_DATE_DRIFT <= start
        and end <= leaflet.valid_until + MAX_OFFER_DATE_DRIFT
    )
    return (start, end) if plausible else (leaflet.valid_from, leaflet.valid_until)
