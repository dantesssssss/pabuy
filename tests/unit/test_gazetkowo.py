"""Reading gazetkowo.pl pages. The fixtures are hand-written to the pages' shape (December 2026),
not copies of them."""

import json
from datetime import date
from typing import Any

import pytest

from checklist_bot.application.interfaces.deals import DealSourceError
from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.deals.gazetkowo import (
    PAGE_IMAGE_SIZE,
    check_url,
    parse_leaflet_page,
    parse_store_page,
)

LIDL_FOOD = "01a26d91-aaeb-79db-850e-f6910b53f28d"
LIDL_NON_FOOD = "01a24ea9-dfe9-7fe3-829c-5e17c0632a76"
BIEDRONKA = "01a273d5-9e4b-76d9-8cfc-594056f1d17e"
CDN = "https://cdn1.promotons.com/resize?fileName=production/gazetkowo/newspapers"


def listed(url: str, coverage: str, name: str = "Gazetka") -> dict[str, Any]:
    return {
        "@type": "ListItem",
        "item": {
            "@type": ["OfferCatalog", "DigitalDocument"],
            "name": name,
            "url": url,
            "temporalCoverage": coverage,
        },
    }


def store_page(*elements: dict[str, Any]) -> str:
    breadcrumbs = {"@context": "https://schema.org", "@type": "BreadcrumbList"}
    leaflets = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "ItemList",
                "name": "Aktualne gazetki promocyjne",
                "itemListElement": elements,
            }
        ],
    }
    scripts = "".join(
        f'<script type="application/ld+json">{json.dumps(block, ensure_ascii=False)}</script>'
        for block in (breadcrumbs, leaflets)
    )
    return f"<html><head>{scripts}</head><body><h1>Lidl</h1></body></html>"


def leaflet_page(*objects: dict[str, Any]) -> str:
    """The Next.js payload, serialised and split into string chunks as the site does."""
    compact = json.dumps({"newspapers": list(objects)}, ensure_ascii=False, separators=(",", ":"))
    payload = f"0:{compact}"
    middle = len(payload) // 2
    chunks = "".join(
        f"<script>self.__next_f.push([1,{json.dumps(part)}])</script>"
        for part in (payload[:middle], payload[middle:])
    )
    return f"<html><body><script>self.__next_f=self.__next_f||[]</script>{chunks}</body></html>"


def newspaper(leaflet_id: str, *orders: int, host: str = CDN) -> dict[str, Any]:
    return {
        "id": leaflet_id,
        "customName": "To się opłaca",
        "startAt": "2026-12-14 00:00:00",
        "images": [
            {
                "id": f"img-{order}",
                "imageUrl": f"{host}/{leaflet_id}/page-{order}.webp",
                "order": order,
            }
            for order in orders
        ],
    }


def test_the_store_page_lists_the_stores_leaflets_with_their_dates() -> None:
    html = store_page(
        listed(
            f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/{LIDL_FOOD}",
            "2026-12-14/2026-12-16",
            "To się opłaca: Od poniedziałku",
        ),
        listed(
            f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/{LIDL_NON_FOOD}",
            "2026-12-14/2026-12-20",
        ),
    )

    leaflets = parse_store_page(html, Store.LIDL)

    assert [(r.source_id, r.valid_from, r.valid_until) for r in leaflets] == [
        (LIDL_FOOD, date(2026, 12, 14), date(2026, 12, 16)),
        (LIDL_NON_FOOD, date(2026, 12, 14), date(2026, 12, 20)),
    ]
    assert leaflets[0].title == "To się opłaca: Od poniedziałku"
    assert leaflets[0].store is Store.LIDL
    assert leaflets[0].url.endswith(f"/spozywcze/lidl/{LIDL_FOOD}")


def test_other_chains_and_malformed_entries_on_the_store_page_are_left_out() -> None:
    html = store_page(
        # "Related leaflets" of another chain.
        listed(
            f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/biedronka/{BIEDRONKA}",
            "2026-12-14/2026-12-19",
        ),
        listed(
            f"https://evil.example/gazetki-promocyjne/spozywcze/lidl/{LIDL_FOOD}",
            "2026-12-14/2026-12-16",
        ),
        listed(
            "https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/gazetka-13",
            "2026-12-14/2026-12-16",
        ),
        listed(
            f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/{LIDL_FOOD}", "next week"
        ),
        listed(
            f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/{LIDL_FOOD}",
            "2026-12-16/2026-12-14",
        ),
        {"@type": "ListItem"},
    )

    assert parse_store_page(html, Store.LIDL) == []


def test_a_list_none_of_whose_leaflets_can_be_read_means_the_site_changed() -> None:
    """Finding nothing every morning would hide it, and deal search would quietly go stale."""
    html = store_page(
        listed(
            f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/{LIDL_FOOD}",
            "2026-12-14T00:00:00+01:00/2026-12-16T23:59:59+01:00",
        ),
        listed(
            f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/biedronka/{BIEDRONKA}",
            "2026-12-14T00:00:00+01:00/2026-12-19T23:59:59+01:00",
        ),
    )

    with pytest.raises(DealSourceError, match="none of the 2 leaflets"):
        parse_store_page(html, Store.LIDL)


def test_a_store_with_no_leaflets_today_has_an_empty_list() -> None:
    assert parse_store_page(store_page(), Store.ROSSMANN) == []


def test_a_leaflet_listed_twice_is_returned_once() -> None:
    entry = listed(
        f"https://www.gazetkowo.pl/gazetki-promocyjne/spozywcze/lidl/{LIDL_FOOD}",
        "2026-12-14/2026-12-16",
    )

    assert len(parse_store_page(store_page(entry, entry), Store.LIDL)) == 1


def test_a_store_page_without_a_leaflet_list_means_the_site_changed() -> None:
    with pytest.raises(DealSourceError, match="no leaflet list"):
        parse_store_page("<html><body>Nowy wygląd!</body></html>", Store.HEBE)


def test_the_leaflet_page_gives_its_own_pages_in_order() -> None:
    html = leaflet_page(newspaper(BIEDRONKA, 0, 1), newspaper(LIDL_FOOD, 2, 0, 1))

    pages = parse_leaflet_page(html, LIDL_FOOD)

    assert [page.number for page in pages] == [1, 2, 3]
    assert [page.url.split("/")[-1] for page in pages] == [
        f"page-0.webp&{PAGE_IMAGE_SIZE}",
        f"page-1.webp&{PAGE_IMAGE_SIZE}",
        f"page-2.webp&{PAGE_IMAGE_SIZE}",
    ]


def test_pages_without_a_usable_order_go_last() -> None:
    leaflet = newspaper(LIDL_FOOD, 1, 0)
    leaflet["images"].append({"imageUrl": f"{CDN}/{LIDL_FOOD}/extra.webp", "order": None})
    leaflet["images"].insert(0, {"imageUrl": f"{CDN}/{LIDL_FOOD}/odd.webp", "order": "first"})

    pages = parse_leaflet_page(leaflet_page(leaflet), LIDL_FOOD)

    assert [page.url.split("/")[-1].split("&")[0] for page in pages] == [
        "page-0.webp",
        "page-1.webp",
        "odd.webp",
        "extra.webp",
    ]


def test_a_leaflet_page_without_the_leaflet_means_the_site_changed() -> None:
    with pytest.raises(DealSourceError, match="no page list"):
        parse_leaflet_page(leaflet_page(newspaper(BIEDRONKA, 0)), LIDL_FOOD)


def test_page_images_off_the_allowed_hosts_are_refused() -> None:
    html = leaflet_page(newspaper(LIDL_FOOD, 0, host="https://images.example/leaflets"))

    with pytest.raises(DealSourceError, match="refusing"):
        parse_leaflet_page(html, LIDL_FOOD)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.gazetkowo.pl/sieci-handlowe/lidl",
        "https://gazetkowo.pl.evil.example/x",
        "https://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
        "https://[www.gazetkowo.pl/x",
    ],
)
def test_only_https_to_the_allowed_hosts_is_fetched(url: str) -> None:
    with pytest.raises(DealSourceError):
        check_url(url)


def test_the_allowed_hosts_pass() -> None:
    check_url("https://www.gazetkowo.pl/sieci-handlowe/lidl")
    check_url(f"{CDN}/x/page-1.webp")
