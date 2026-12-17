"""Deal search in conversations with the bot: real dispatcher, real SQLite, Telegram recorded,
and a fake standing in for the AI model."""

import re
from datetime import UTC, datetime, timedelta

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot_harness import ANNA, BORIS, CAROL, BotHarness, Calls
from checklist_bot.application.interfaces.deals import ExtractionError
from checklist_bot.application.services.deal_service import DealService
from checklist_bot.domain.entities import Leaflet, Offer
from checklist_bot.domain.entities.deals import store_date
from checklist_bot.domain.enums import Store
from checklist_bot.infrastructure.persistence.repositories.checklist_repository import (
    SqlAlchemyChecklistRepository,
    SqlAlchemyItemRepository,
)
from checklist_bot.infrastructure.persistence.repositories.deal_repository import (
    SqlAlchemyDealRepository,
)
from checklist_bot.infrastructure.persistence.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from checklist_bot.infrastructure.persistence.unit_of_work import SqlAlchemyUnitOfWork
from checklist_bot.presentation.telegram.deal_notices import send_deal_notices
from checklist_bot.presentation.telegram.handlers.errors import GENERIC_ERROR
from checklist_bot.presentation.telegram.keyboards.checklists import DealStores, ShowMembers
from fakes import FakeItemMatcher

type SessionFactory = async_sessionmaker[AsyncSession]


async def import_offers(
    session_factory: SessionFactory, *products: tuple[str, int], store: Store = Store.LIDL
) -> None:
    """A leaflet of ``store`` running this week, as the morning job saves it."""
    today = store_date(datetime.now(UTC))
    leaflet = Leaflet.create(
        store=store,
        source_id=f"{store.value}-{products[0][0]}",
        title="Leaflet",
        source_url="https://www.gazetkowo.pl/x",
        valid_from=today - timedelta(days=1),
        valid_until=today + timedelta(days=5),
        now=datetime.now(UTC),
    )
    offers = [
        Offer.create(
            leaflet=leaflet,
            product=product,
            price_grosze=price,
            regular_price_grosze=None,
            promo=None,
            conditions=None,
            valid_from=None,
            valid_until=None,
            page=1,
        )
        for product, price in products
    ]
    async with session_factory() as session, session.begin():
        await SqlAlchemyDealRepository(session).save_leaflet(leaflet, offers)


async def groceries(bot: BotHarness, *items: str) -> None:
    await bot.send("/newlist")
    await bot.tap("🛒 Shopping")
    await bot.send("Groceries")
    await bot.send("\n".join(items))


def answer(calls: Calls) -> AnswerCallbackQuery:
    [found] = [call for call in calls if isinstance(call, AnswerCallbackQuery)]
    return found


async def test_pick_a_store_and_see_its_deals_on_the_list(session_factory: SessionFactory) -> None:
    matcher = FakeItemMatcher()
    matcher.words["молоко"] = "Mleko"
    anna = BotHarness(session_factory, item_matcher=matcher)
    await import_offers(session_factory, ("Mleko UHT 1 l", 279), ("Mleko 2 l", 449))
    await groceries(anna, "молоко", "Chleb")

    await anna.tap("🏷 Find deals")
    assert "sent to Google Gemini" in anna.latest_text()
    await anna.tap("⬜ Lidl")
    assert "✅ Lidl" in anna.labels()

    calls = await anna.tap("🏷 Show deals")
    # The tap is answered before the slow part, and the screen says what is going on.
    assert answer(calls).text == "🔎 Looking for deals…"
    edits = [call.text or "" for call in calls if isinstance(call, EditMessageText)]
    assert edits[0].startswith("🔎 Looking for deals…")
    assert "Lidl: Mleko UHT 1 l — <b>2,79 zł</b>" in anna.latest_text()
    assert "Lidl: Mleko 2 l — <b>4,49 zł</b>" in anna.latest_text()
    assert "No deals for Chleb." in anna.latest_text()

    await anna.tap("⬅️ Back")
    assert "☐ молоко · 🏷 2,79 zł" in anna.labels()
    assert "☐ Chleb" in anna.labels()

    # Nothing changed since: the deals found are shown without asking the model again.
    calls = await anna.tap("🏷 Deals (1)")
    assert answer(calls).text is None
    assert len(matcher.calls) == 1


async def test_offer_and_item_names_are_escaped(session_factory: SessionFactory) -> None:
    matcher = FakeItemMatcher()
    matcher.words["<i>cat</i>"] = "<b>"
    anna = BotHarness(session_factory, item_matcher=matcher)
    await import_offers(session_factory, ("<b>Tom & Jerry</b>", 999))
    await groceries(anna, "<i>cat</i>")

    await anna.tap("🏷 Find deals")
    await anna.tap("⬜ Lidl")
    await anna.tap("🏷 Show deals")

    assert "<b>&lt;i&gt;cat&lt;/i&gt;</b>" in anna.latest_text()
    assert "Lidl: &lt;b&gt;Tom &amp; Jerry&lt;/b&gt; — " in anna.latest_text()


async def test_when_the_model_fails_the_screen_says_so(session_factory: SessionFactory) -> None:
    matcher = FakeItemMatcher()
    matcher.failure = ExtractionError("Gemini answered HTTP 503")
    anna = BotHarness(session_factory, item_matcher=matcher)
    await import_offers(session_factory, ("Mleko", 279))
    await groceries(anna, "Mleko")
    await anna.tap("🏷 Find deals")
    await anna.tap("⬜ Lidl")

    calls = await anna.tap("🏷 Show deals")

    assert "Couldn't look for new deals just now" in anna.latest_text()
    assert "503" not in anna.latest_text()
    assert not answer(calls).show_alert
    assert "⚙️ Stores" in anna.labels()


async def test_the_other_members_hear_of_store_changes(session_factory: SessionFactory) -> None:
    anna = BotHarness(session_factory, item_matcher=FakeItemMatcher())
    await groceries(anna, "Mleko")
    boris = BotHarness(session_factory, BORIS, alongside=anna)
    await anna.tap("👥 Members")
    [link] = [c for c in await anna.tap("🔗 Invite someone") if isinstance(c, SendMessage)]
    token = re.search(r"\?start=([\w-]+)", link.text)
    assert token
    await boris.send(f"/start {token.group(1)}")
    await boris.tap("✅ Join")

    await boris.tap("🏷 Find deals")
    await boris.tap("⬜ Biedronka")
    await boris.tap("🚫 Turn off")

    told = "\n".join(boris.sent_to(ANNA))
    assert "🏷 now looks for deals at Biedronka" in told
    assert "🏷 turned deal search off" in told
    assert "🏷 Find deals" in boris.labels()


async def test_a_forged_store_choice_for_someone_elses_list_is_refused(
    session_factory: SessionFactory,
) -> None:
    anna = BotHarness(session_factory, item_matcher=FakeItemMatcher())
    await groceries(anna, "Mleko")
    await anna.tap("🏷 Find deals")
    choose_lidl = anna.button_data("⬜ Lidl")
    boris = BotHarness(session_factory, BORIS, alongside=anna)

    calls = await boris.tap_data(choose_lidl)

    assert answer(calls).show_alert
    assert answer(calls).text == "This list no longer exists, or you are not a member of it."
    assert not any(isinstance(call, EditMessageText) for call in calls)
    await anna.tap("⬅️ Back")
    assert "🏷 Find deals" in anna.labels()


async def test_to_do_lists_have_no_deal_search(session_factory: SessionFactory) -> None:
    anna = BotHarness(session_factory, item_matcher=FakeItemMatcher())
    await anna.send("/newlist")
    await anna.tap("📝 To-do")
    await anna.send("Chores")
    await anna.send("Laundry")
    assert not any("deals" in label for label in anna.labels())
    list_id = ShowMembers.unpack(anna.button_data("👥 Members")).list_id

    calls = await anna.tap_data(DealStores(list_id=list_id).pack())

    assert answer(calls).text == "Deal search is for shopping lists."


async def test_without_a_gemini_key_there_is_no_deal_search(
    session_factory: SessionFactory,
) -> None:
    anna = BotHarness(session_factory)
    await groceries(anna, "Mleko")
    assert not any("deals" in label for label in anna.labels())
    list_id = ShowMembers.unpack(anna.button_data("👥 Members")).list_id

    calls = await anna.tap_data(DealStores(list_id=list_id).pack())

    assert answer(calls).text == "Deal search isn't available right now."
    assert "☐ Mleko" in anna.labels()


async def test_an_unexpected_failure_replaces_the_waiting_screen(
    session_factory: SessionFactory,
) -> None:
    matcher = FakeItemMatcher()
    matcher.failure = RuntimeError("bug")
    anna = BotHarness(session_factory, item_matcher=matcher)
    await import_offers(session_factory, ("Mleko", 279))
    await groceries(anna, "Mleko")
    await anna.tap("🏷 Find deals")
    await anna.tap("⬜ Lidl")

    await anna.tap("🏷 Show deals")

    assert anna.latest_text() == GENERIC_ERROR
    await anna.tap("⬅️ Back")
    assert "☐ Mleko" in anna.labels()


async def morning_job(
    session_factory: SessionFactory, matcher: FakeItemMatcher, bot: BotHarness
) -> None:
    """What ``checklist-bot deals`` does after importing, with ``bot``'s Telegram."""
    async with session_factory() as session:
        service = DealService(
            SqlAlchemyChecklistRepository(session),
            SqlAlchemyItemRepository(session),
            SqlAlchemyDealRepository(session),
            SqlAlchemyUserRepository(session),
            SqlAlchemyUnitOfWork(session),
            matcher=matcher,
        )
        await service.match_lists()
        notices = await service.new_deal_notices()
    await send_deal_notices(bot.bot, notices)


async def test_members_get_a_message_about_new_deals(session_factory: SessionFactory) -> None:
    matcher = FakeItemMatcher()
    matcher.words.update({"Mleko": "Mleko", "Kawa": "Kawa"})
    anna = BotHarness(session_factory, item_matcher=matcher)
    await import_offers(session_factory, ("Mleko stare", 249))
    await groceries(anna, "Mleko", "Kawa")
    boris = BotHarness(session_factory, BORIS, alongside=anna)
    await anna.tap("👥 Members")
    [link] = [c for c in await anna.tap("🔗 Invite someone") if isinstance(c, SendMessage)]
    token = re.search(r"\?start=([\w-]+)", link.text)
    assert token
    await boris.send(f"/start {token.group(1)}")
    await boris.tap("✅ Join")
    await anna.send("/lists")
    await anna.tap("🛒 Groceries · 0/2")
    await anna.tap("🏷 Find deals")
    await anna.tap("⬜ Lidl")

    await import_offers(session_factory, ("Mleko UHT 1 l", 279), ("Kawa ziarnista", 2499))
    await morning_job(session_factory, matcher, anna)

    news = (
        "🏷 New deals for 🛒 <b>Groceries</b>\n<b>Mleko</b> · Lidl: Mleko UHT 1 l — <b>2,79 zł</b>"
    )
    assert anna.sent_to(BORIS)[-1].startswith(news)
    assert "Mleko stare" not in anna.sent_to(BORIS)[-1]  # known before deal search began
    assert "<b>Kawa</b> · Lidl: Kawa ziarnista — <b>24,99 zł</b>" in anna.latest_text()

    await anna.tap("🏷 Show deals")
    assert anna.latest_text().startswith("🏷 <b>Deals</b> for 🛒 <b>Groceries</b>")

    # The next morning brings nothing new: nobody hears anything.
    told = len(anna.sent_to(BORIS))
    await morning_job(session_factory, matcher, anna)
    assert len(anna.sent_to(BORIS)) == told


async def test_members_mute_deal_messages_about_an_item(session_factory: SessionFactory) -> None:
    matcher = FakeItemMatcher()
    matcher.words.update({"Mleko": "Mleko", "Kawa": "Kawa"})
    anna = BotHarness(session_factory, item_matcher=matcher)
    await groceries(anna, "Mleko", "Kawa")
    boris = BotHarness(session_factory, BORIS, alongside=anna)
    await anna.tap("👥 Members")
    [link] = [c for c in await anna.tap("🔗 Invite someone") if isinstance(c, SendMessage)]
    token = re.search(r"\?start=([\w-]+)", link.text)
    assert token
    await boris.send(f"/start {token.group(1)}")
    await boris.tap("✅ Join")
    await anna.send("/lists")
    await anna.tap("🛒 Groceries · 0/2")
    await anna.tap("🏷 Find deals")
    await anna.tap("⬜ Lidl")
    await import_offers(session_factory, ("Mleko UHT 1 l", 279))
    await morning_job(session_factory, matcher, anna)
    assert anna.labels() == ["🏷 Show deals", "🔕 Mute items"]

    await anna.tap("🔕 Mute items")
    assert anna.latest_text().startswith("🔔 <b>Deal messages</b> for 🛒 <b>Groceries</b>")
    assert anna.labels() == ["🔔 Mleko", "🔔 Kawa", "⬅️ Back"]
    mute_kawa = anna.button_data("🔔 Kawa")
    await anna.tap("🔔 Mleko")
    assert anna.labels() == ["🔕 Mleko", "🔔 Kawa", "⬅️ Back"]
    assert "🔕 turned off deal messages for Mleko" in "\n".join(anna.sent_to(BORIS))

    await anna.tap("⬅️ Back")
    assert anna.latest_text().startswith("🏷 <b>Deals</b> for 🛒 <b>Groceries</b>")
    await anna.tap("🔔 Deal messages")
    assert "🔕 Mleko" in anna.labels()

    # Someone who is not on the list cannot switch its items, even with a copied button.
    carol = BotHarness(session_factory, CAROL, alongside=anna)
    calls = await carol.tap_data(mute_kawa)
    assert answer(calls).show_alert
    assert answer(calls).text == "This item no longer exists."

    told = len(anna.sent_to(BORIS))
    await import_offers(session_factory, ("Mleko 2 l", 449), ("Kawa ziarnista", 2499))
    await morning_job(session_factory, matcher, anna)
    [news] = anna.sent_to(BORIS)[told:]
    assert "<b>Kawa</b> · Lidl: Kawa ziarnista" in news
    assert "Mleko" not in news
