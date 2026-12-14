"""Whole conversations with the bot: real dispatcher, real SQLite, Telegram recorded."""

from uuid import uuid4

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot_harness import BORIS, BotHarness
from checklist_bot.presentation.telegram.keyboards.checklists import SetItemDone

type SessionFactory = async_sessionmaker[AsyncSession]


async def create_groceries(bot: BotHarness, *items: str) -> None:
    await bot.send("/newlist")
    await bot.tap("🛒 Shopping")
    await bot.send("Groceries")
    if items:
        await bot.send("\n".join(items))


async def test_create_a_list_add_items_and_tick_them_off(session_factory: SessionFactory) -> None:
    bot = BotHarness(session_factory)

    await create_groceries(bot)
    assert "Groceries" in bot.latest_text()
    assert "No items yet." in bot.latest_text()

    await bot.send("Milk\n\n  Bread  ")
    assert bot.labels()[:2] == ["☐ Milk", "☐ Bread"]

    calls = await bot.tap("☐ Milk")
    assert any(isinstance(call, EditMessageText) for call in calls)
    assert any(isinstance(call, AnswerCallbackQuery) for call in calls)
    assert "1 of 2 done" in bot.latest_text()
    assert "☐ Milk" not in bot.labels()

    await bot.tap("👁 Show done (1)")
    assert "☑ Milk" in bot.labels()

    await bot.tap("☑ Milk")
    assert "0 of 2 done" in bot.latest_text()
    assert "☐ Milk" in bot.labels()

    # A double tap: the second changes nothing, which must still end the write transaction.
    tick_milk = bot.button_data("☐ Milk")
    await bot.tap_data(tick_milk)
    await bot.tap_data(tick_milk)
    assert "1 of 2 done" in bot.latest_text()


async def test_lists_overview_opens_a_list(session_factory: SessionFactory) -> None:
    bot = BotHarness(session_factory)
    await create_groceries(bot, "Milk")

    await bot.send("/lists")
    assert "🛒 Groceries · 0/1" in bot.labels()

    await bot.tap("🛒 Groceries · 0/1")
    assert "☐ Milk" in bot.labels()


async def test_a_blank_name_is_refused_and_the_bot_keeps_waiting(
    session_factory: SessionFactory,
) -> None:
    bot = BotHarness(session_factory)
    await bot.send("/newlist")
    await bot.tap("📝 To-do")

    [refusal] = await bot.send("   ")
    assert isinstance(refusal, SendMessage)
    assert "cannot be empty" in refusal.text

    await bot.send("Chores")
    assert "Chores" in bot.latest_text()


async def test_text_without_an_open_list_points_to_the_commands(
    session_factory: SessionFactory,
) -> None:
    [reply] = await BotHarness(session_factory).send("Milk")

    assert isinstance(reply, SendMessage)
    assert "/lists" in reply.text


async def test_edit_mode_removes_items_and_clear_done_empties_completed(
    session_factory: SessionFactory,
) -> None:
    bot = BotHarness(session_factory)
    await create_groceries(bot, "Milk", "Bread", "Eggs")

    await bot.tap("✏️ Edit")
    await bot.tap("❌ Milk")
    assert "❌ Milk" not in bot.labels()
    await bot.tap("✔️ Done")

    await bot.tap("☐ Bread")
    await bot.tap("👁 Show done (1)")
    clear_done = bot.button_data("🧹 Clear done")
    await bot.tap_data(clear_done)
    assert bot.labels()[0] == "☐ Eggs"
    assert "0 of 1 done" in bot.latest_text()

    # A double tap: nothing is left to clear, which must still end the write transaction.
    await bot.tap_data(clear_done)
    assert "0 of 1 done" in bot.latest_text()


async def test_owner_deletes_a_list_after_confirming(session_factory: SessionFactory) -> None:
    bot = BotHarness(session_factory)
    await create_groceries(bot, "Milk")

    await bot.tap("✏️ Edit")
    await bot.tap("🗑 Delete list")
    assert "cannot be undone" in bot.latest_text()
    await bot.tap("🗑 Yes, delete")

    assert "Deleted <b>Groceries</b>" in bot.latest_text()
    assert bot.labels() == ["➕ New list"]


async def test_forged_callback_for_another_users_item_is_refused(
    session_factory: SessionFactory,
) -> None:
    anna = BotHarness(session_factory)
    await create_groceries(anna, "Milk")
    tick_milk = anna.button_data("☐ Milk")
    boris = BotHarness(session_factory, BORIS)

    calls = await boris.tap_data(tick_milk)

    [alert] = [call for call in calls if isinstance(call, AnswerCallbackQuery)]
    assert alert.show_alert is True
    assert alert.text == "This item no longer exists."
    assert not any(isinstance(call, EditMessageText) for call in calls)

    await anna.send("/lists")
    assert "🛒 Groceries · 0/1" in anna.labels()


async def test_user_text_is_escaped_in_messages(session_factory: SessionFactory) -> None:
    bot = BotHarness(session_factory)
    await bot.send("/newlist")
    await bot.tap("📝 To-do")

    await bot.send("<b>Tom & Jerry</b>")

    assert "&lt;b&gt;Tom &amp; Jerry&lt;/b&gt;" in bot.latest_text()


async def test_opening_a_list_abandons_naming_a_new_one(session_factory: SessionFactory) -> None:
    """Regression: the bot kept waiting for a name, so the next item became a new list."""
    bot = BotHarness(session_factory)
    await create_groceries(bot)
    await bot.send("/lists")
    open_groceries = bot.button_data("🛒 Groceries · 0/0")
    await bot.send("/newlist")
    await bot.tap("📝 To-do")  # the bot now waits for a list name

    await bot.tap_data(open_groceries)  # from the earlier /lists message
    await bot.send("Bread")

    assert "Groceries" in bot.latest_text()
    assert "☐ Bread" in bot.labels()
    await bot.send("/lists")
    assert bot.labels() == ["🛒 Groceries · 0/1", "➕ New list"]


async def test_cancel_abandons_naming_a_new_list(session_factory: SessionFactory) -> None:
    bot = BotHarness(session_factory)
    await bot.send("/newlist")
    await bot.tap("🛒 Shopping")

    [reply] = await bot.send("/cancel")
    assert isinstance(reply, SendMessage)
    assert reply.text == "Cancelled. No list was created."

    [hint] = await bot.send("Milk")
    assert isinstance(hint, SendMessage)
    assert "/newlist" in hint.text


async def test_an_error_that_cannot_be_shown_is_only_logged(
    session_factory: SessionFactory,
) -> None:
    """Regression: if Telegram rejected the error alert, that failure escaped the handler."""
    bot = BotHarness(session_factory, telegram_fails=True)
    unknown_item = SetItemDone(item_id=uuid4(), done=True, show_done=False).pack()

    calls = await bot.tap_data(unknown_item)

    [alert] = calls
    assert isinstance(alert, AnswerCallbackQuery)
    assert alert.text == "This item no longer exists."
