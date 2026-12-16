"""Ports for deal search: where leaflets come from, what reads offers from their pages, and
what matches a list's items with offers.

Implementations live in ``infrastructure.deals``. They raise the exceptions below, never
their own library's, so services can tell a broken source from a used-up quota.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol
from uuid import UUID

from checklist_bot.domain.entities import ListItem, Offer
from checklist_bot.domain.enums import Store


class DealSourceError(Exception):
    """The leaflet source could not be read: network trouble, or a page it no longer understands."""


class ExtractionError(Exception):
    """The AI model could not read offers or match items, after any retries."""


class QuotaExhaustedError(ExtractionError):
    """The AI provider's quota for today is used up. Trying again today is pointless."""


class ModelBusyError(ExtractionError):
    """The AI provider answered that it is overloaded, or too busy for us this minute, through
    every retry. That passes on its own: the work waits for the next run, not for an admin."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LeafletRef:
    """A leaflet as the source lists it: enough to decide whether to import it."""

    store: Store
    source_id: str
    title: str
    url: str
    valid_from: date
    valid_until: date


@dataclass(frozen=True, slots=True, kw_only=True)
class PageRef:
    number: int  # from 1
    url: str


@dataclass(frozen=True, slots=True, kw_only=True)
class PageImage:
    number: int
    mime_type: str
    data: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class OfferDraft:
    """An offer as read from a page, before the domain validates it."""

    product: str
    price_grosze: int | None
    regular_price_grosze: int | None
    promo: str | None
    conditions: str | None
    valid_from: date | None
    valid_until: date | None
    page: int


class LeafletSource(Protocol):
    async def current_leaflets(self, store: Store) -> list[LeafletRef]:
        """The store's leaflets the source shows as current or upcoming."""
        ...

    async def pages(self, leaflet: LeafletRef) -> list[PageRef]:
        """The leaflet's pages, in order."""
        ...

    async def download(self, page: PageRef) -> PageImage: ...


class OfferExtractor(Protocol):
    async def extract(self, leaflet: LeafletRef, pages: Sequence[PageImage]) -> list[OfferDraft]:
        """The grocery offers printed on ``pages``. Non-grocery products are left out."""
        ...


class ItemMatcher(Protocol):
    """Matches list items with offers in two steps, so that the AI model never reads every
    offer: search words for each item name, which find a few candidate offers without it
    (``OfferSearch``), and then which of an item's candidates are that product."""

    async def search_words(self, titles: Sequence[str]) -> dict[str, list[str]]:
        """For each item name, in whatever language, the Polish words or word beginnings
        that leaflets' names of such a product contain, folded (``fold``). Every title has
        an entry: an empty list when the model had no usable words for it, or none at all."""
        ...

    async def match(
        self, candidates: Sequence[tuple[ListItem, Sequence[Offer]]]
    ) -> dict[UUID, list[UUID]]:
        """For each item, the IDs of those of its own candidate offers that are that
        product. Items without any are left out."""
        ...
