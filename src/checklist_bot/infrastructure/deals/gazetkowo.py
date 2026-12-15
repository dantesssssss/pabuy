"""Leaflets from gazetkowo.pl, which carries all five chains' leaflets as page images.

- A store page (``/sieci-handlowe/<slug>``) lists the current and upcoming leaflets in a
  schema.org ``ItemList`` (JSON-LD), with each leaflet's URL and dates.
- A leaflet page embeds its own data in the Next.js payload (``self.__next_f.push``): an
  object whose ``id`` is the leaflet's, with ``images`` in page order.

Both are parsed by the pure functions below, so tests need no network. Requests go only to
the hosts in ``ALLOWED_HOSTS``, over HTTPS, without following redirects, a second apart.
robots.txt allows everything and the site's terms say nothing about automated access
(checked 2026-12-15).
"""

import asyncio
import json
import re
import sys
import time
from collections.abc import Iterator
from datetime import date
from html.parser import HTMLParser
from typing import Any, NamedTuple, Self
from urllib.parse import urlsplit
from uuid import UUID

import aiohttp

from checklist_bot.application.interfaces.deals import (
    DealSourceError,
    LeafletRef,
    PageImage,
    PageRef,
)
from checklist_bot.domain.enums import Store

BASE_URL = "https://www.gazetkowo.pl"
ALLOWED_HOSTS = frozenset({"www.gazetkowo.pl", "cdn1.promotons.com"})
STORE_SLUGS = {
    Store.LIDL: "lidl",
    Store.BIEDRONKA: "biedronka",
    Store.AUCHAN: "auchan",
    Store.ROSSMANN: "rossmann",
    Store.HEBE: "hebe",
}
# 1280 px wide keeps prices legible at about 1 100 tokens a page (the originals are ~1 960).
PAGE_IMAGE_SIZE = "w=1280&f=webp&q=70"
MAX_HTML_BYTES = 3_000_000
MAX_IMAGE_BYTES = 5_000_000
REQUEST_INTERVAL_SECONDS = 1.0

_FLIGHT_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')


class GazetkowoSource:
    """``LeafletSource`` for gazetkowo.pl. The session is the caller's to close."""

    def __init__(
        self, session: aiohttp.ClientSession, *, interval: float = REQUEST_INTERVAL_SECONDS
    ) -> None:
        self._session = session
        self._interval = interval
        self._last_request = -interval

    async def current_leaflets(self, store: Store) -> list[LeafletRef]:
        html = await self._get_text(f"{BASE_URL}/sieci-handlowe/{STORE_SLUGS[store]}")
        return parse_store_page(html, store)

    async def pages(self, leaflet: LeafletRef) -> list[PageRef]:
        return parse_leaflet_page(await self._get_text(leaflet.url), leaflet.source_id)

    async def download(self, page: PageRef) -> PageImage:
        data, content_type = await self._get(page.url, limit=MAX_IMAGE_BYTES)
        if not content_type.startswith("image/"):
            msg = f"page {page.number} is {content_type or 'not an image'}"
            raise DealSourceError(msg)
        return PageImage(number=page.number, mime_type=content_type, data=data)

    async def _get_text(self, url: str) -> str:
        data, _ = await self._get(url, limit=MAX_HTML_BYTES)
        return data.decode("utf-8", errors="replace")

    async def _get(self, url: str, *, limit: int) -> tuple[bytes, str]:
        check_url(url)
        wait = self._last_request + self._interval - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        path = urlsplit(url).path
        try:
            async with self._session.get(url, allow_redirects=False) as response:
                if response.status != 200:
                    msg = f"HTTP {response.status} for {path}"
                    raise DealSourceError(msg)
                data = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    data += chunk
                    if len(data) > limit:
                        msg = f"{path} is larger than {limit} bytes"
                        raise DealSourceError(msg)
                return bytes(data), response.content_type
        except (aiohttp.ClientError, TimeoutError) as error:
            msg = f"{type(error).__name__} for {path}"
            raise DealSourceError(msg) from error
        finally:
            self._last_request = time.monotonic()


def check_url(url: str) -> None:
    """Refuse anything but HTTPS to the allowed hosts: URLs come from the pages we read."""
    try:
        parts = urlsplit(url)
        scheme, host = parts.scheme, parts.hostname
    except ValueError:
        msg = "refusing to fetch a malformed URL"
        raise DealSourceError(msg) from None
    if scheme != "https" or host not in ALLOWED_HOSTS:
        msg = f"refusing to fetch {scheme}://{host}"
        raise DealSourceError(msg)


def parse_store_page(html: str, store: Store) -> list[LeafletRef]:
    """The store's leaflets from the page's JSON-LD ``ItemList``.

    The page also lists other chains' leaflets; only this store's are returned. Raises
    ``DealSourceError`` when there is no list, or when not one of its entries can be read:
    either means the page changed, and finding nothing would hide that.
    """
    slug = STORE_SLUGS[store]
    scripts = _Scripts.read(html)
    lists = [node for block in scripts.json_ld for node in _item_lists(block)]
    if not lists:
        msg = f"no leaflet list on the {slug} page"
        raise DealSourceError(msg)
    elements = [element for node in lists for element in node.get("itemListElement") or []]
    listed = [entry for entry in map(_listed, elements) if entry is not None]
    if elements and not listed:
        msg = f"none of the {len(elements)} leaflets on the {slug} page could be read"
        raise DealSourceError(msg)
    leaflets: dict[str, LeafletRef] = {}
    for entry in listed:
        if entry.slug == slug:
            ref = LeafletRef(
                store=store,
                source_id=entry.source_id,
                title=entry.title,
                url=f"{BASE_URL}{entry.path}",
                valid_from=entry.valid_from,
                valid_until=entry.valid_until,
            )
            leaflets.setdefault(ref.source_id, ref)
    return list(leaflets.values())


def parse_leaflet_page(html: str, source_id: str) -> list[PageRef]:
    """The leaflet's pages, in order, from the object with its ID in the Next.js payload."""
    payload = "".join(_flight_strings(_Scripts.read(html).inline))
    leaflet = _object_with_id(payload, source_id)
    if leaflet is None:
        msg = f"no page list for leaflet {source_id}"
        raise DealSourceError(msg)
    images = sorted(
        (image for image in leaflet["images"] if isinstance(image, dict)), key=_page_order
    )
    pages: list[PageRef] = []
    for number, image in enumerate(images, start=1):
        url = image.get("imageUrl")
        if not isinstance(url, str):
            continue
        check_url(url)
        separator = "&" if "?" in url else "?"
        pages.append(PageRef(number=number, url=f"{url}{separator}{PAGE_IMAGE_SIZE}"))
    if not pages:
        msg = f"leaflet {source_id} has no pages"
        raise DealSourceError(msg)
    return pages


class _Scripts(HTMLParser):
    """The contents of a page's JSON-LD scripts and of its inline scripts."""

    def __init__(self) -> None:
        super().__init__()
        self.json_ld: list[str] = []
        self.inline: list[str] = []
        self._target: list[str] | None = None
        self._parts: list[str] = []

    @classmethod
    def read(cls, html: str) -> Self:
        parser = cls()
        parser.feed(html)
        parser.close()
        return parser

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "script":
            return
        attributes = dict(attrs)
        if attributes.get("type") == "application/ld+json":
            self._target = self.json_ld
        elif "src" not in attributes:
            self._target = self.inline
        self._parts = []

    def handle_data(self, data: str) -> None:
        if self._target is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._target is not None:
            self._target.append("".join(self._parts))
            self._target = None


def _item_lists(block: str) -> Iterator[dict[str, Any]]:
    try:
        data = json.loads(block)
    except json.JSONDecodeError:
        return
    nodes = data.get("@graph", [data]) if isinstance(data, dict) else data
    if isinstance(nodes, list):
        yield from (
            node for node in nodes if isinstance(node, dict) and node.get("@type") == "ItemList"
        )


class _Entry(NamedTuple):
    """A leaflet in a store page's list, of any chain."""

    slug: str
    source_id: str
    path: str
    title: str
    valid_from: date
    valid_until: date


def _listed(element: object) -> _Entry | None:
    """One ``ItemList`` entry as a leaflet, or None if it cannot be read as one."""
    item = element.get("item") if isinstance(element, dict) else None
    if not isinstance(item, dict):
        return None
    url, coverage, name = item.get("url"), item.get("temporalCoverage"), item.get("name")
    if not isinstance(url, str) or not isinstance(coverage, str):
        return None
    try:
        parts = urlsplit(url)
        segments = parts.path.strip("/").split("/")
        # https://www.gazetkowo.pl/gazetki-promocyjne/<category>/<store>/<leaflet uuid>
        if (
            parts.scheme != "https"
            or parts.hostname not in ALLOWED_HOSTS
            or len(segments) != 4
            or segments[0] != "gazetki-promocyjne"
        ):
            return None
        source_id = str(UUID(segments[3]))
        start, end = (date.fromisoformat(day) for day in coverage.split("/"))
    except ValueError:
        return None
    if start > end:
        return None
    return _Entry(
        slug=segments[2],
        source_id=source_id,
        path=parts.path,
        title=name if isinstance(name, str) else "",
        valid_from=start,
        valid_until=end,
    )


def _page_order(image: dict[str, Any]) -> int:
    """A page's place in the leaflet; pages without a usable one go last."""
    order = image.get("order")
    if isinstance(order, int) and not isinstance(order, bool):
        return order
    return sys.maxsize


def _flight_strings(scripts: list[str]) -> Iterator[str]:
    """The string chunks of the Next.js payload; together they are one serialised stream."""
    for script in scripts:
        for literal in _FLIGHT_CHUNK.findall(script):
            try:
                chunk = json.loads(literal)
            except json.JSONDecodeError:
                continue
            if isinstance(chunk, str):
                yield chunk


def _object_with_id(payload: str, object_id: str) -> dict[str, Any] | None:
    """The first JSON object in ``payload`` with this ``id`` and a list of ``images``."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{"id":"' + re.escape(object_id) + '"', payload):
        try:
            candidate, _ = decoder.raw_decode(payload, match.start())
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and isinstance(candidate.get("images"), list):
            return candidate
    return None
