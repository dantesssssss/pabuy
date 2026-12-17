"""Deal search on shopping lists: choosing stores, when items are matched with offers, and
what happens when the AI model cannot be asked."""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from checklist_bot.application.interfaces.deals import (
    ExtractionError,
    ModelBusyError,
    QuotaExhaustedError,
)
from checklist_bot.application.services import deal_service
from checklist_bot.application.services.checklist_service import ChecklistService
from checklist_bot.application.services.deal_service import (
    MAX_MATCHES_PER_ITEM,
    DealService,
    MatchBudget,
    find_candidates,
)
from checklist_bot.domain.entities import DealRun, Leaflet, ListItem, ListMember, Offer, User
from checklist_bot.domain.enums import ListType, Store
from checklist_bot.domain.exceptions import (
    DealsNotAvailableError,
    ItemNotFoundError,
    ListNotFoundError,
)
from fakes import (
    FakeChecklistRepository,
    FakeDealRepository,
    FakeItemMatcher,
    FakeItemRepository,
    FakeUnitOfWork,
    FakeUserRepository,
)

# Tuesday 15 December 2026, noon in Warsaw.
START = datetime(2026, 12, 15, 11, 0, tzinfo=UTC)
TODAY = date(2026, 12, 15)


class Harness:
    def __init__(self) -> None:
        self.now = START
        self.users = FakeUserRepository()
        self.items = FakeItemRepository()
        self.checklists = FakeChecklistRepository(self.items)
        self.deals = FakeDealRepository(self.checklists, self.items)
        self.uow = FakeUnitOfWork()
        self.matcher = FakeItemMatcher()
        self.budget = MatchBudget(per_day=3)
        self.lists = ChecklistService(
            self.checklists, self.items, self.users, self.uow, clock=self.clock, deals=self.deals
        )
        self.service = DealService(
            self.checklists,
            self.items,
            self.deals,
            self.users,
            self.uow,
            matcher=self.matcher,
            clock=self.clock,
            budget=self.budget,
        )

    def clock(self) -> datetime:
        return self.now

    def tick(self) -> None:
        self.now += timedelta(seconds=1)

    def user(self, telegram_id: int, name: str) -> User:
        user = User.register(telegram_id=telegram_id, first_name=name, username=None, now=START)
        self.users.users[telegram_id] = user
        return user

    async def new_list(
        self, owner: User, *titles: str, list_type: ListType = ListType.SHOPPING
    ) -> UUID:
        checklist = await self.lists.create_list(actor=owner, name="Groceries", list_type=list_type)
        if titles:
            await self.lists.add_items(actor=owner, list_id=checklist.id, titles=titles)
        return checklist.id

    async def offer(
        self,
        product: str,
        price: int | None = 299,
        *,
        store: Store = Store.LIDL,
        valid_from: date = date(2026, 12, 14),
        valid_until: date = date(2026, 12, 20),
    ) -> Offer:
        """A leaflet with one offer, imported now."""
        leaflet = Leaflet.create(
            store=store,
            source_id=product,
            title=f"Leaflet with {product}",
            source_url="https://www.gazetkowo.pl/x",
            valid_from=valid_from,
            valid_until=valid_until,
            now=self.now,
        )
        made = Offer.create(
            leaflet=leaflet,
            product=product,
            price_grosze=price,
            regular_price_grosze=None,
            promo=None if price else "1+1 gratis",
            conditions=None,
            valid_from=None,
            valid_until=None,
            page=1,
        )
        await self.deals.save_leaflet(leaflet, [made])
        return made

    async def item(self, list_id: UUID, title: str) -> ListItem:
        [item] = [i for i in await self.items.for_list(list_id) if i.title == title]
        return item


@pytest.fixture
def h() -> Harness:
    return Harness()


async def test_any_member_chooses_stores_and_the_others_hear_of_it(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))

    change = await h.service.set_store(actor=boris, list_id=list_id, store=Store.LIDL, watch=True)
    await h.service.set_store(actor=boris, list_id=list_id, store=Store.HEBE, watch=True)

    assert [u.first_name for u in change.notify] == ["Anna"]
    saved = await h.checklists.get(list_id)
    assert saved is not None
    assert saved.deal_stores == {Store.LIDL, Store.HEBE}


async def test_choosing_a_store_already_chosen_tells_no_one(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna)
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    again = await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    assert again.notify == []


async def test_turning_deal_search_off_drops_every_store(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna)
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    change = await h.service.turn_off(actor=anna, list_id=list_id)

    assert change.checklist.deal_stores == frozenset()
    assert not await h.deals.needs_matching(list_id)


async def test_only_members_choose_stores(h: Harness) -> None:
    anna, mallory = h.user(1, "Anna"), h.user(3, "Mallory")
    list_id = await h.new_list(anna)

    with pytest.raises(ListNotFoundError):
        await h.service.set_store(actor=mallory, list_id=list_id, store=Store.LIDL, watch=True)
    with pytest.raises(ListNotFoundError):
        await h.service.deals(actor=mallory, list_id=list_id)


async def test_a_to_do_list_has_no_deal_search(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, list_type=ListType.TODO)

    with pytest.raises(DealsNotAvailableError):
        await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    with pytest.raises(DealsNotAvailableError):
        await h.service.deals(actor=anna, list_id=list_id)


async def test_the_first_look_at_deals_asks_the_model_and_later_looks_do_not(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "молоко", "Chleb")
    milk = await h.offer("Mleko UHT 3,2% 1 l", 279)
    cheaper_milk = await h.offer("Mleko łaciate 1 l", 249)
    h.matcher.words["молоко"] = "Mleko"
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    assert await h.service.needs_matching(actor=anna, list_id=list_id)

    first = await h.service.deals(actor=anna, list_id=list_id)
    second = await h.service.deals(actor=anna, list_id=list_id)

    assert len(h.matcher.calls) == 1
    milk_item = await h.item(list_id, "молоко")
    assert first.offers == {milk_item.id: [cheaper_milk, milk]}
    assert second.offers == first.offers
    assert [item.title for item in first.items] == ["молоко", "Chleb"]
    assert not first.check_failed
    assert not await h.service.needs_matching(actor=anna, list_id=list_id)


async def test_only_open_items_and_the_watched_stores_running_offers_are_sent(
    h: Harness,
) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko", "Masło")
    await h.lists.set_item_completed(
        actor=anna, item_id=(await h.item(list_id, "Masło")).id, completed=True
    )
    await h.offer("Mleko Lidl")
    await h.offer("Mleko Hebe", store=Store.HEBE)
    await h.offer("Mleko next week", valid_from=date(2026, 12, 21), valid_until=date(2026, 12, 23))
    await h.offer("Mleko last week", valid_from=date(2026, 12, 7), valid_until=date(2026, 12, 14))
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    await h.service.deals(actor=anna, list_id=list_id)

    [(items, offers)] = h.matcher.calls
    assert items == ["Mleko"]
    assert sorted(offers) == ["Mleko Lidl", "Mleko next week"]


async def test_a_list_is_matched_again_after_a_new_item_or_an_untick(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.offer("Mleko 1 l")
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    await h.service.deals(actor=anna, list_id=list_id)
    milk = await h.item(list_id, "Mleko")

    h.tick()
    await h.lists.set_item_completed(actor=anna, item_id=milk.id, completed=True)
    assert not await h.deals.needs_matching(list_id)

    h.tick()
    await h.lists.set_item_completed(actor=anna, item_id=milk.id, completed=False)
    assert await h.deals.needs_matching(list_id)
    await h.service.deals(actor=anna, list_id=list_id)

    h.tick()
    await h.lists.add_items(actor=anna, list_id=list_id, titles=["Jajka"])
    assert await h.deals.needs_matching(list_id)


async def test_a_list_is_matched_again_when_its_stores_get_new_offers(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    await h.service.deals(actor=anna, list_id=list_id)

    h.tick()
    await h.offer("Mleko Hebe", store=Store.HEBE)
    assert not await h.deals.needs_matching(list_id)

    h.tick()
    await h.offer("Mleko Lidl")
    assert await h.deals.needs_matching(list_id)


async def test_changing_stores_drops_the_matches_found_for_the_old_ones(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.offer("Mleko Lidl")
    h.matcher.words["Mleko"] = "Mleko"
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    assert (await h.service.deals(actor=anna, list_id=list_id)).offers

    await h.service.set_store(actor=anna, list_id=list_id, store=Store.HEBE, watch=True)
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=False)

    assert await h.deals.matched_offers(list_id, today=TODAY) == {}
    assert await h.deals.needs_matching(list_id)


async def test_when_the_model_fails_the_deals_found_before_are_shown(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.offer("Mleko 1 l")
    h.matcher.words["Mleko"] = "Mleko"
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    await h.service.deals(actor=anna, list_id=list_id)
    h.tick()
    await h.lists.add_items(actor=anna, list_id=list_id, titles=["Jajka"])
    h.matcher.failure = ExtractionError("Gemini answered HTTP 503")

    view = await h.service.deals(actor=anna, list_id=list_id)

    assert view.check_failed
    assert [o.product for offers in view.offers.values() for o in offers] == ["Mleko 1 l"]
    assert await h.deals.needs_matching(list_id)


async def test_when_the_first_match_fails_there_are_no_deals_to_show(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.offer("Mleko 1 l")
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    h.matcher.failure = QuotaExhaustedError("Gemini answered HTTP 429")

    view = await h.service.deals(actor=anna, list_id=list_id)

    assert view.check_failed
    assert view.offers == {}


async def test_an_answer_is_dropped_if_the_stores_changed_while_the_model_thought(
    h: Harness,
) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.offer("Mleko Lidl")
    h.matcher.words["Mleko"] = "Mleko"
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    async def switch_to_hebe() -> None:
        await h.service.set_store(actor=anna, list_id=list_id, store=Store.HEBE, watch=True)
        await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=False)

    h.matcher.meanwhile = switch_to_hebe
    await h.service.deals(actor=anna, list_id=list_id)

    assert h.deals.matches == {}
    assert await h.deals.needs_matching(list_id)


async def test_an_item_added_while_the_model_thought_is_matched_next_time(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    await h.offer("Mleko 1 l")

    async def add_eggs() -> None:
        h.tick()
        await h.lists.add_items(actor=anna, list_id=list_id, titles=["Jajka"])

    h.matcher.meanwhile = add_eggs
    await h.service.deals(actor=anna, list_id=list_id)

    assert await h.deals.needs_matching(list_id)


async def test_a_list_without_items_or_offers_is_matched_without_asking_the_model(
    h: Harness,
) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna)
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    view = await h.service.deals(actor=anna, list_id=list_id)

    assert h.matcher.calls == []
    assert view.items == []
    assert not await h.deals.needs_matching(list_id)


async def test_the_daily_job_matches_every_list_that_is_due(h: Harness) -> None:
    anna = h.user(1, "Anna")
    due = await h.new_list(anna, "Mleko")
    also_due = await h.new_list(anna, "Masło")
    off = await h.new_list(anna, "Chleb")
    await h.offer("Mleko 1 l")
    await h.offer("Masło 200 g")
    for list_id in (due, also_due):
        await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    report = await h.service.match_lists()

    assert report.matched == 2
    assert [items for items, _ in h.matcher.calls] == [["Mleko"], ["Masło"]]
    assert await h.deals.lists_needing_matching() == []
    assert off not in h.deals.match_times


async def test_the_daily_job_reports_a_failed_list_and_stops_at_the_quota(h: Harness) -> None:
    anna = h.user(1, "Anna")
    for title in ("Mleko", "Masło"):
        list_id = await h.new_list(anna, title)
        await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    await h.offer("Mleko 1 l")
    h.matcher.failure = ExtractionError("Gemini answered HTTP 500")

    failed = await h.service.match_lists()
    h.matcher.failure = QuotaExhaustedError("Gemini answered HTTP 429")
    stopped = await h.service.match_lists()

    assert (failed.matched, len(failed.failures)) == (0, 2)
    assert "Gemini answered HTTP 500" in failed.failures[0]
    assert stopped.quota_exhausted
    assert stopped.failures == []
    # Each list fails at its first request, for search words; the quota stops at the first.
    assert len(h.matcher.word_calls) == 3


async def test_a_list_gemini_is_too_busy_for_stays_due_without_failing(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    await h.offer("Mleko 1 l")
    h.matcher.failure = ModelBusyError("Gemini answered HTTP 503")

    busy = await h.service.match_lists()

    assert (busy.matched, busy.postponed, busy.failures) == (0, 1, [])
    assert await h.deals.lists_needing_matching() == [list_id]
    h.matcher.failure = None
    assert (await h.service.match_lists()).matched == 1


async def test_the_list_marks_items_with_the_cheapest_offer_running_today(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko", "Masło", "Jajka")
    await h.offer("Mleko 1 l", 279)
    await h.offer("Mleko 2 l", 449)
    await h.offer(
        "Masło next week", 399, valid_from=date(2026, 12, 21), valid_until=date(2026, 12, 23)
    )
    await h.offer("Jajka 10 szt.", 999)
    h.matcher.words.update({"Mleko": "Mleko", "Masło": "Masło", "Jajka": "Jajka"})
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    await h.service.deals(actor=anna, list_id=list_id)
    eggs = await h.item(list_id, "Jajka")
    await h.lists.set_item_completed(actor=anna, item_id=eggs.id, completed=True)

    view = await h.lists.view(actor=anna, list_id=list_id)

    milk = await h.item(list_id, "Mleko")
    assert view.deal_search
    assert {item_id: offer.product for item_id, offer in view.deals.items()} == {
        milk.id: "Mleko 1 l"
    }


async def test_without_deal_search_the_list_has_no_marks(h: Harness) -> None:
    anna = h.user(1, "Anna")
    plain = ChecklistService(h.checklists, h.items, h.users, h.uow, clock=h.clock)
    list_id = await h.new_list(anna, "Mleko")

    view = await plain.view(actor=anna, list_id=list_id)

    assert not view.deal_search
    assert view.deals == {}


async def test_the_cheapest_offers_running_and_starting_later_are_kept(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    for n in range(MAX_MATCHES_PER_ITEM):
        await h.offer(f"Mleko drogie {n}", 900 + n)
    await h.offer(
        "Mleko next week", 99, valid_from=date(2026, 12, 21), valid_until=date(2026, 12, 23)
    )
    await h.offer("Mleko tanie", 249)
    h.matcher.words["Mleko"] = "Mleko"
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    view = await h.service.deals(actor=anna, list_id=list_id)

    [offers] = view.offers.values()
    kept = {o.product for o in offers}
    assert len(kept) == MAX_MATCHES_PER_ITEM + 1
    assert {"Mleko tanie", "Mleko next week"} <= kept
    assert f"Mleko drogie {MAX_MATCHES_PER_ITEM - 1}" not in kept  # the dearest running one
    marks = (await h.lists.view(actor=anna, list_id=list_id)).deals
    assert [o.product for o in marks.values()] == ["Mleko tanie"]


async def test_a_failure_leaves_nothing_uncommitted(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Mleko")
    await h.offer("Mleko 1 l")
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    h.matcher.failure = RuntimeError("unexpected")

    with pytest.raises(RuntimeError):
        await h.service.deals(actor=anna, list_id=list_id)

    assert h.uow.rollbacks == 1


async def test_each_user_has_a_daily_allowance_of_matches(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna, "Mleko")
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))
    await h.offer("Mleko 1 l")
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)

    async def change_and_look(actor: User) -> bool:
        h.tick()
        await h.lists.add_items(actor=anna, list_id=list_id, titles=[f"item {h.now.second}"])
        return (await h.service.deals(actor=actor, list_id=list_id)).limit_reached

    assert [await change_and_look(anna) for _ in range(4)] == [False, False, False, True]
    assert len(h.matcher.calls) == 3
    assert not await h.service.needs_matching(actor=anna, list_id=list_id)

    assert not await change_and_look(boris)  # an allowance of their own

    h.now += timedelta(days=1)
    assert not await change_and_look(anna)


def test_a_budget_starts_afresh_every_day() -> None:
    budget = MatchBudget(per_day=1)
    anna, boris = uuid4(), uuid4()

    assert budget.take(anna, TODAY)
    assert not budget.take(anna, TODAY)
    assert not budget.left(anna, TODAY)
    assert budget.take(boris, TODAY)
    assert budget.left(anna, TODAY + timedelta(days=1))
    assert budget.take(anna, TODAY + timedelta(days=1))


# --- New-deal messages ---


async def shared_groceries(h: Harness, *titles: str) -> tuple[User, UUID]:
    """Anna's list with Boris as a member, watching Lidl, matched once."""
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    list_id = await h.new_list(anna, *titles)
    await h.checklists.add_member(ListMember.editor(list_id=list_id, user_id=boris.id, now=START))
    h.matcher.words.update({title: title for title in titles})
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.LIDL, watch=True)
    await h.service.deals(actor=anna, list_id=list_id)
    h.tick()
    return anna, list_id


async def test_members_hear_of_deals_in_leaflets_saved_since(h: Harness) -> None:
    await h.offer("Mleko stare")  # saved before deal search was turned on
    _, list_id = await shared_groceries(h, "Mleko", "Chleb", "Masło")
    await h.offer("Mleko 1 l", 279)
    await h.offer("Mleko 2 l", 449)
    await h.offer("Masło", None)
    await h.offer("Kawa")
    await h.service.match_lists()

    [notice] = await h.service.new_deal_notices()

    assert notice.checklist.id == list_id
    assert [(item.title, [o.product for o in offers]) for item, offers in notice.deals] == [
        ("Mleko", ["Mleko 1 l", "Mleko 2 l"]),
        ("Masło", ["Masło"]),
    ]
    assert {user.first_name for user in notice.notify} == {"Anna", "Boris"}
    assert notice.today == TODAY
    assert await h.service.new_deal_notices() == []  # told once


async def test_a_list_not_matched_yet_is_told_on_a_later_run(h: Harness) -> None:
    await shared_groceries(h, "Mleko")
    await h.offer("Mleko 1 l")
    h.matcher.failure = ExtractionError("Gemini answered HTTP 503")
    await h.service.match_lists()

    assert await h.service.new_deal_notices() == []

    h.tick()
    h.matcher.failure = None
    await h.service.match_lists()
    [notice] = await h.service.new_deal_notices()
    assert [item.title for item, _ in notice.deals] == ["Mleko"]


async def test_news_a_list_was_matched_with_is_told_though_it_changed_since(
    h: Harness,
) -> None:
    anna, list_id = await shared_groceries(h, "Mleko")
    await h.offer("Mleko 1 l")
    await h.service.match_lists()  # the morning run, which tells no one yet

    # Before noon: an item is added and a new leaflet comes, but Gemini is busy at noon.
    h.tick()
    h.matcher.words["Chleb"] = "Chleb"
    await h.lists.add_items(actor=anna, list_id=list_id, titles=["Chleb"])
    await h.offer("Chleb 500 g")
    h.matcher.failure = ExtractionError("Gemini answered HTTP 503")
    await h.service.match_lists()

    [notice] = await h.service.new_deal_notices()
    assert [(item.title, [o.product for o in offers]) for item, offers in notice.deals] == [
        ("Mleko", ["Mleko 1 l"])
    ]

    # The leaflet saved after that match is news once the list is matched again.
    h.tick()
    h.matcher.failure = None
    await h.service.match_lists()
    [notice] = await h.service.new_deal_notices()
    assert [(item.title, [o.product for o in offers]) for item, offers in notice.deals] == [
        ("Chleb", ["Chleb 500 g"])
    ]


async def test_an_item_added_after_the_match_news_came_from_counts_as_told(
    h: Harness,
) -> None:
    """Chosen with the user (2026-12-17): the morning news goes out at noon even when Gemini
    cannot match the list again; an offer from before that match is then no news for an item
    added after it, as for any item added after the members were told."""
    anna, list_id = await shared_groceries(h, "Mleko")
    await h.offer("Mleko 1 l")
    await h.offer("Chleb 500 g")
    await h.service.match_lists()

    h.tick()
    h.matcher.words["Chleb"] = "Chleb"
    await h.lists.add_items(actor=anna, list_id=list_id, titles=["Chleb"])
    h.matcher.failure = ExtractionError("Gemini answered HTTP 503")
    await h.service.match_lists()
    [notice] = await h.service.new_deal_notices()
    assert [item.title for item, _ in notice.deals] == ["Mleko"]

    h.tick()
    h.matcher.failure = None
    await h.service.match_lists()
    assert await h.service.new_deal_notices() == []
    view = await h.service.deals(actor=anna, list_id=list_id)
    assert [o.product for o in view.offers[(await h.item(list_id, "Chleb")).id]] == [
        "Chleb 500 g"
    ]  # still on the Deals screen


async def test_an_old_offer_found_for_a_new_item_is_no_news(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko")
    await h.offer("Jajka 10 szt.")
    await h.service.match_lists()
    assert await h.service.new_deal_notices() == []  # no new item had a deal in it

    h.tick()
    h.matcher.words["Jajka"] = "Jajka"
    await h.lists.add_items(actor=anna, list_id=list_id, titles=["Jajka"])
    await h.service.match_lists()

    assert await h.service.new_deal_notices() == []
    assert (await h.service.deals(actor=anna, list_id=list_id)).offers  # shown when looked at


async def test_a_store_chosen_now_brings_news_only_from_its_next_leaflets(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko")
    await h.offer("Mleko Hebe", store=Store.HEBE)
    h.tick()
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.HEBE, watch=True)
    await h.service.match_lists()

    assert await h.service.new_deal_notices() == []


async def test_ticked_items_and_ended_offers_are_no_news(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko", "Masło")
    await h.offer("Mleko 1 l")
    await h.offer("Masło stare", valid_from=date(2026, 12, 7), valid_until=date(2026, 12, 14))
    await h.service.match_lists()
    milk = await h.item(list_id, "Mleko")
    await h.lists.set_item_completed(actor=anna, item_id=milk.id, completed=True)

    assert await h.service.new_deal_notices() == []


async def test_lists_without_deal_search_are_never_told(h: Harness) -> None:
    anna = h.user(1, "Anna")
    await h.new_list(anna, "Mleko")
    await h.offer("Mleko 1 l")

    assert await h.service.new_deal_notices() == []


async def test_next_weeks_deal_is_news_however_many_run_now(h: Harness) -> None:
    for n in range(MAX_MATCHES_PER_ITEM + 2):
        await h.offer(f"Mleko {n}", 300 + n)
    await shared_groceries(h, "Mleko")
    await h.offer(
        "Mleko next week", 199, valid_from=date(2026, 12, 21), valid_until=date(2026, 12, 23)
    )
    await h.service.match_lists()

    [notice] = await h.service.new_deal_notices()

    [(_, offers)] = notice.deals
    assert [o.product for o in offers] == ["Mleko next week"]


async def test_choosing_another_store_keeps_the_news_not_told_yet(h: Harness) -> None:
    await h.offer("Mleko Hebe", store=Store.HEBE)
    anna, list_id = await shared_groceries(h, "Mleko")
    await h.offer("Mleko Lidl")
    h.matcher.failure = ExtractionError("Gemini answered HTTP 503")
    await h.service.match_lists()
    assert await h.service.new_deal_notices() == []  # not matched yet

    h.tick()
    await h.service.set_store(actor=anna, list_id=list_id, store=Store.HEBE, watch=True)
    h.matcher.failure = None
    await h.service.match_lists()

    [notice] = await h.service.new_deal_notices()
    assert [o.product for _, offers in notice.deals for o in offers] == ["Mleko Lidl"]


async def watching_lidl(h: Harness, owner: User, *titles: str) -> UUID:
    list_id = await h.new_list(owner, *titles)
    await h.service.set_store(actor=owner, list_id=list_id, store=Store.LIDL, watch=True)
    return list_id


async def test_search_words_are_asked_once_per_item_and_never_shared(h: Harness) -> None:
    anna, boris = h.user(1, "Anna"), h.user(2, "Boris")
    await h.offer("Mleko 1 l")
    list_id = await watching_lidl(h, anna, "Mleko", "mleko!")
    await h.service.deals(actor=anna, list_id=list_id)

    h.tick()
    await h.lists.add_items(actor=anna, list_id=list_id, titles=["Chleb"])
    await h.service.deals(actor=anna, list_id=list_id)
    other = await watching_lidl(h, boris, "Mleko")
    await h.service.deals(actor=boris, list_id=other)

    # "mleko!" is asked with "Mleko"; then only the new item; Boris's list asks for itself.
    assert h.matcher.word_calls == [["Mleko"], ["Chleb"], ["Mleko"]]
    words = {i.title: h.deals.words[i.id] for i in await h.items.for_list(list_id)}
    assert words == {"Mleko": ["mleko"], "mleko!": ["mleko"], "Chleb": ["chleb"]}


async def test_items_named_without_letters_are_asked_about_one_by_one(h: Harness) -> None:
    anna = h.user(1, "Anna")
    await h.offer("Mleko 1 l")
    list_id = await watching_lidl(h, anna, "🥛", "🍞")

    await h.service.deals(actor=anna, list_id=list_id)

    assert h.matcher.word_calls == [["🥛", "🍞"]]


async def test_an_item_the_model_names_no_words_for_is_not_asked_again(h: Harness) -> None:
    anna = h.user(1, "Anna")
    await h.offer("Mleko 1 l")
    list_id = await watching_lidl(h, anna, "Mleko", "asdf")

    async def answer_milk_only(titles: Sequence[str]) -> dict[str, list[str]]:
        h.matcher.word_calls.append(list(titles))
        return {"Mleko": ["mleko"]}

    h.matcher.search_words = answer_milk_only  # type: ignore[method-assign]
    await h.service.deals(actor=anna, list_id=list_id)

    asdf = await h.item(list_id, "asdf")
    assert h.deals.words[asdf.id] == []
    assert not await h.service.needs_matching(actor=anna, list_id=list_id)


async def test_items_whose_words_find_no_offer_are_not_sent(h: Harness) -> None:
    anna = h.user(1, "Anna")
    await h.offer("Mleko 1 l")
    await h.offer("Masło 200 g")
    mixed = await watching_lidl(h, anna, "Mleko", "Chleb")
    only_bread = await watching_lidl(h, anna, "Chleb")

    await h.service.deals(actor=anna, list_id=mixed)
    view = await h.service.deals(actor=anna, list_id=only_bread)

    # Chleb found nothing: it is not sent, and a list of only Chleb asks for no match.
    assert h.matcher.calls == [(["Mleko"], ["Mleko 1 l"])]
    assert view.offers == {}
    assert not view.check_failed
    assert not await h.service.needs_matching(actor=anna, list_id=only_bread)


async def test_search_words_are_kept_when_the_match_fails(h: Harness) -> None:
    anna = h.user(1, "Anna")
    await h.offer("Mleko 1 l")
    list_id = await watching_lidl(h, anna, "Mleko")

    async def fail() -> None:
        raise ExtractionError("Gemini answered HTTP 500")

    h.matcher.meanwhile = fail
    failed = await h.service.deals(actor=anna, list_id=list_id)
    h.matcher.meanwhile = None
    await h.service.deals(actor=anna, list_id=list_id)

    assert failed.check_failed
    assert h.matcher.word_calls == [["Mleko"]]
    assert len(h.matcher.calls) == 2


async def test_candidates_are_the_most_specific_and_cheapest_running_and_later_finds(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(deal_service, "MAX_RUNNING_CANDIDATES", 3)
    monkeypatch.setattr(deal_service, "MAX_LATER_CANDIDATES", 1)
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "ser żółty")
    [item] = await h.items.for_list(list_id)
    monday, wednesday = date(2026, 12, 21), date(2026, 12, 23)
    offers = [
        await h.offer("Serek wiejski", 199),
        await h.offer("Serek homogenizowany", 149),
        await h.offer("Ser żółty Gouda", 899),
        await h.offer("Ser żółty Edamski", None),  # "1+1 gratis": counts as cheap
        await h.offer("Ser żółty Królewski", 999, valid_from=monday, valid_until=wednesday),
        await h.offer("Serek grani", 99, valid_from=monday, valid_until=wednesday),
    ]

    [(_, sent)] = find_candidates([item], {item.id: ["ser", "ser zolty"]}, offers, TODAY)

    assert [o.product for o in sent] == [
        "Ser żółty Edamski",
        "Ser żółty Gouda",
        "Serek homogenizowany",  # only "ser" found it, so after every "ser zolty" find
        "Ser żółty Królewski",  # next week's: never crowded out by today's
    ]


# --- Muting deal messages per item ---


async def test_any_member_mutes_an_item_for_everyone_and_the_others_hear_of_it(
    h: Harness,
) -> None:
    anna, list_id = await shared_groceries(h, "Mleko", "Chleb")
    boris = h.users.users[2]
    mleko = await h.item(list_id, "Mleko")

    change, view, item = await h.service.set_deal_messages(actor=boris, item_id=mleko.id, on=False)

    assert [u.first_name for u in change.notify] == ["Anna"]
    assert item.title == "Mleko"
    assert view.muted == {mleko.id}
    assert [i.title for i in view.items] == ["Mleko", "Chleb"]
    seen_by_anna = await h.service.deal_messages(actor=anna, list_id=list_id)
    assert seen_by_anna.muted == {mleko.id}


async def test_a_muted_item_is_left_out_of_messages_but_keeps_its_deals(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko", "Chleb")
    mleko = await h.item(list_id, "Mleko")
    await h.service.set_deal_messages(actor=anna, item_id=mleko.id, on=False)
    await h.offer("Mleko 1 l")
    await h.offer("Chleb 500 g")
    await h.service.match_lists()

    [notice] = await h.service.new_deal_notices()

    assert [item.title for item, _ in notice.deals] == ["Chleb"]
    view = await h.service.deals(actor=anna, list_id=list_id)
    assert [o.product for o in view.offers[mleko.id]] == ["Mleko 1 l"]


async def test_a_list_whose_only_news_is_muted_gets_no_message(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko")
    mleko = await h.item(list_id, "Mleko")
    await h.service.set_deal_messages(actor=anna, item_id=mleko.id, on=False)
    await h.offer("Mleko 1 l")
    await h.service.match_lists()

    assert await h.service.new_deal_notices() == []


async def test_turning_messages_back_on_announces_only_what_comes_after(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko")
    mleko = await h.item(list_id, "Mleko")
    await h.service.set_deal_messages(actor=anna, item_id=mleko.id, on=False)
    await h.offer("Mleko 1 l")
    await h.service.match_lists()
    await h.service.new_deal_notices()  # the muted news counts as told

    h.tick()
    change, view, _ = await h.service.set_deal_messages(actor=anna, item_id=mleko.id, on=True)
    assert view.muted == frozenset()
    assert [u.first_name for u in change.notify] == ["Boris"]
    assert await h.service.new_deal_notices() == []

    h.tick()
    await h.offer("Mleko 2 l", 449)
    await h.service.match_lists()
    [notice] = await h.service.new_deal_notices()
    assert [[o.product for o in offers] for _, offers in notice.deals] == [["Mleko 2 l"]]


async def test_muting_an_item_already_muted_tells_no_one(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko")
    mleko = await h.item(list_id, "Mleko")
    await h.service.set_deal_messages(actor=anna, item_id=mleko.id, on=False)

    change, view, _ = await h.service.set_deal_messages(actor=anna, item_id=mleko.id, on=False)

    assert change.notify == []
    assert view.muted == {mleko.id}


async def test_the_switches_list_only_open_items(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko", "Chleb")
    chleb = await h.item(list_id, "Chleb")
    await h.lists.set_item_completed(actor=anna, item_id=chleb.id, completed=True)

    view = await h.service.deal_messages(actor=anna, list_id=list_id)

    assert [item.title for item in view.items] == ["Mleko"]


async def test_only_members_switch_an_items_messages(h: Harness) -> None:
    _, list_id = await shared_groceries(h, "Mleko")
    mleko = await h.item(list_id, "Mleko")
    stranger = h.user(3, "Eve")

    with pytest.raises(ItemNotFoundError):
        await h.service.set_deal_messages(actor=stranger, item_id=mleko.id, on=False)
    with pytest.raises(ListNotFoundError):
        await h.service.deal_messages(actor=stranger, list_id=list_id)
    assert h.deals.muted == set()


async def test_switching_a_removed_item_says_it_is_gone(h: Harness) -> None:
    anna, list_id = await shared_groceries(h, "Mleko")
    mleko = await h.item(list_id, "Mleko")
    await h.lists.remove_item(actor=anna, item_id=mleko.id)

    with pytest.raises(ItemNotFoundError):
        await h.service.set_deal_messages(actor=anna, item_id=uuid4(), on=False)
    with pytest.raises(ItemNotFoundError):
        await h.service.set_deal_messages(actor=anna, item_id=mleko.id, on=False)


async def test_to_do_lists_have_no_deal_messages_to_switch(h: Harness) -> None:
    anna = h.user(1, "Anna")
    list_id = await h.new_list(anna, "Call mum", list_type=ListType.TODO)
    item = await h.item(list_id, "Call mum")

    with pytest.raises(DealsNotAvailableError):
        await h.service.set_deal_messages(actor=anna, item_id=item.id, on=False)
    assert h.deals.muted == set()


async def test_a_run_of_the_job_is_kept_for_thirty_days(h: Harness) -> None:
    def a_run(started_at: datetime) -> DealRun:
        return DealRun.record(
            started_at=started_at,
            finished_at=started_at + timedelta(minutes=1),
            leaflets_imported=0,
            offers_imported=0,
            leaflets_deleted=0,
            leaflets_postponed=0,
            lists_matched=0,
            lists_postponed=0,
            lists_told=None,
            quota_exhausted=False,
            failures=[],
            quota_day=TODAY,
            model_requests={1: 2},
            keys_used_up={},
        )

    old = a_run(START - deal_service.RUNS_KEPT - timedelta(minutes=1))
    kept = a_run(START - deal_service.RUNS_KEPT)
    h.deals.runs = [old, kept]

    await h.service.record_run(a_run(START))

    assert [run.started_at for run in h.deals.runs] == [kept.started_at, START]
    assert h.uow.commits == 1
