"""The daily leaflet import for deal search: new leaflets in, ended ones out.

Run by ``checklist-bot deals`` (main.py), not by the bot. Every network call (the leaflet
source, the AI model) happens outside a write transaction: the offers of each request are
saved and committed after it, so the bot's writes never wait for this job's I/O, and a run
that stops part-way (the model's daily quota, a failure) loses at most one request's work.
The next run goes on from there.
"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta

from checklist_bot.application.interfaces.clock import Clock, utc_now
from checklist_bot.application.interfaces.deals import (
    DealSourceError,
    ExtractionError,
    LeafletRef,
    LeafletSource,
    ModelBusyError,
    OfferDraft,
    OfferExtractor,
    QuotaExhaustedError,
)
from checklist_bot.application.interfaces.repositories import DealRepository
from checklist_bot.application.interfaces.unit_of_work import UnitOfWork
from checklist_bot.domain.entities import Leaflet, Offer
from checklist_bot.domain.entities.deals import store_date
from checklist_bot.domain.enums import Store
from checklist_bot.domain.exceptions import InvalidLeafletDataError

logger = logging.getLogger(__name__)

# Pages sent to the model at once. Dense food pages hold about ten offers each, and four
# pages keep a request to a few seconds (measured with gemini-3.5-flash-lite).
PAGES_PER_REQUEST = 4
# A leaflet whose first requests find no groceries is a non-food catalogue (Lidl's weekly
# one has 68 pages of tools and textiles): the rest of it is not read.
GROCERY_PROBE_REQUESTS = 3
GROCERY_PROBE_PAGES = GROCERY_PROBE_REQUESTS * PAGES_PER_REQUEST
# Upcoming leaflets are imported this far ahead, so next week's deals show before Monday.
LOOKAHEAD = timedelta(days=7)


@dataclass(kw_only=True)
class ImportReport:
    # Leaflets finished in this run, with their offer counts.
    imported: list[tuple[LeafletRef, int]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    # Leaflets left for the next run because the model was too busy: not failures.
    postponed: list[str] = field(default_factory=list)
    quota_exhausted: bool = False
    deleted: int = 0


class LeafletImportService:
    def __init__(
        self,
        deals: DealRepository,
        uow: UnitOfWork,
        *,
        source: LeafletSource,
        extractor: OfferExtractor,
        clock: Clock = utc_now,
    ) -> None:
        self._deals = deals
        self._uow = uow
        self._source = source
        self._extractor = extractor
        self._clock = clock

    async def import_leaflets(self, stores: Iterable[Store] = tuple(Store)) -> ImportReport:
        """Import the stores' new current and upcoming leaflets, then drop ended ones.

        A store or leaflet that fails is reported and skipped; the others go on. A leaflet
        the model is too busy for is skipped too, but is no failure. Once the model's daily
        quota is used up, nothing more is read today. Either way, the pages read are kept,
        and the next run reads the rest.
        """
        today = store_date(self._clock())
        report = ImportReport()
        for store in stores:
            try:
                listed = await self._source.current_leaflets(store)
            except DealSourceError as error:
                report.failures.append(f"{store.value}: {error}")
                continue
            known = await self._deals.leaflets_of(store)
            for ref in listed:
                leaflet = known.get(ref.source_id)
                if (leaflet is not None and leaflet.finished) or not (
                    ref.valid_until >= today and ref.valid_from <= today + LOOKAHEAD
                ):
                    continue
                try:
                    count = await self._import(ref, leaflet)
                except QuotaExhaustedError:
                    report.quota_exhausted = True
                    logger.warning(
                        "Gemini's daily quota is used up during %r; the rest waits for tomorrow",
                        ref.title,
                    )
                    break
                except ModelBusyError as error:
                    report.postponed.append(f"{store.value} {ref.title!r}")
                    logger.warning(
                        "Gemini is too busy for %r; it waits for the next run: %s", ref.title, error
                    )
                    continue
                except (DealSourceError, ExtractionError, InvalidLeafletDataError) as error:
                    report.failures.append(f"{store.value} {ref.title!r}: {error}")
                    continue
                report.imported.append((ref, count))
            if report.quota_exhausted:
                break

        report.deleted = await self._deals.delete_expired(before=today)
        await self._uow.commit()
        return report

    async def _import(self, ref: LeafletRef, leaflet: Leaflet | None) -> int:
        """Read the leaflet's pages not read yet, saving after each request, then mark it
        finished. Returns how many offers it has."""
        pages = await self._source.pages(ref)
        if leaflet is None:
            leaflet = Leaflet.create(
                store=ref.store,
                source_id=ref.source_id,
                title=ref.title,
                source_url=ref.url,
                valid_from=ref.valid_from,
                valid_until=ref.valid_until,
                now=self._clock(),
            )
            seen: set[tuple[object, ...]] = set()
        else:
            seen = {offer.duplicate_key for offer in await self._deals.offers_of(leaflet.id)}
            logger.info("Going on with %r after page %d", ref.title, leaflet.pages_read)

        unread = [page for page in pages if page.number > leaflet.pages_read]
        for start in range(0, len(unread), PAGES_PER_REQUEST):
            if leaflet.pages_read >= GROCERY_PROBE_PAGES and not seen:
                logger.info("No groceries in the first pages of %r; skipping the rest", ref.title)
                break
            batch = unread[start : start + PAGES_PER_REQUEST]
            images = [await self._source.download(page) for page in batch]
            drafts = await self._extractor.extract(ref, images)
            offers = _new(_offers(leaflet, drafts), seen)
            leaflet.read_through(batch[-1].number, now=self._clock())
            await self._deals.save_leaflet(leaflet, offers)
            await self._uow.commit()
            logger.info(
                "%r: pages %d-%d of %d read, %d new offers",
                ref.title,
                batch[0].number,
                batch[-1].number,
                len(pages),
                len(offers),
            )

        # Saved even without offers, so a non-food leaflet is not read again tomorrow.
        leaflet.finish()
        await self._deals.save_leaflet(leaflet, [])
        await self._uow.commit()
        logger.info("Imported %s %r: %d offers", ref.store.value, ref.title, len(seen))
        return len(seen)


def _offers(leaflet: Leaflet, drafts: Sequence[OfferDraft]) -> list[Offer]:
    offers: list[Offer] = []
    for draft in drafts:
        try:
            offers.append(
                Offer.create(
                    leaflet=leaflet,
                    product=draft.product,
                    price_grosze=draft.price_grosze,
                    regular_price_grosze=draft.regular_price_grosze,
                    promo=draft.promo,
                    conditions=draft.conditions,
                    valid_from=draft.valid_from,
                    valid_until=draft.valid_until,
                    page=draft.page,
                )
            )
        except InvalidLeafletDataError as error:
            logger.debug("Dropped an offer on page %d: %s", draft.page, error)
    dropped = len(drafts) - len(offers)
    if dropped:
        logger.info("Dropped %d unusable offers of %r", dropped, leaflet.title)
    return offers


def _new(offers: list[Offer], seen: set[tuple[object, ...]]) -> list[Offer]:
    """The offers not seen before in this leaflet; an offer is often printed twice. Adds
    them to ``seen``."""
    new: list[Offer] = []
    for offer in offers:
        if offer.duplicate_key not in seen:
            seen.add(offer.duplicate_key)
            new.append(offer)
    return new
