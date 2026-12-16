"""Suggesting thank-you phrases from /settings, and the admin deciding on them.

Anna is the admin (ALERT_CHAT_ID). Boris's bot sends her his suggestion (one dispatcher in
production, a recorder per person here), so its buttons are read from Boris's recorder.
"""

from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot_harness import ANNA, BORIS, BotHarness, Calls
from checklist_bot.domain.entities.thank_you_phrase import MAX_PENDING_SUGGESTIONS

type SessionFactory = async_sessionmaker[AsyncSession]


async def admin_and_boris(
    session_factory: SessionFactory, *, blocked_by: frozenset[int] = frozenset()
) -> tuple[BotHarness, BotHarness]:
    anna = BotHarness(session_factory, ANNA, admin=ANNA)
    await anna.send("/start")
    boris = BotHarness(session_factory, BORIS, alongside=anna, blocked_by=blocked_by)
    await boris.send("/start")
    return anna, boris


async def suggest(boris: BotHarness, *texts: str) -> None:
    for text in texts:
        await boris.send("/settings")
        await boris.tap("💛 Suggest a thank-you")
        await boris.send(text)


def notice(sender: BotHarness, admin: BotHarness) -> tuple[str, dict[str, str]]:
    """The newest suggestion the sender's bot sent the admin, and its buttons' data."""
    [*_, sent] = [
        call
        for call in sender.telegram.requests
        if isinstance(call, SendMessage) and call.chat_id == admin.user.id
    ]
    assert isinstance(sent.reply_markup, InlineKeyboardMarkup)
    buttons = {
        b.text: b.callback_data or "" for row in sent.reply_markup.inline_keyboard for b in row
    }
    return sent.text, buttons


def alert(calls: Calls) -> str | None:
    [answer] = [call for call in calls if isinstance(call, AnswerCallbackQuery)]
    assert answer.show_alert is True
    return answer.text


async def test_a_suggestion_reaches_the_admin_who_adds_it(session_factory: SessionFactory) -> None:
    anna, boris = await admin_and_boris(session_factory)
    await boris.send("/settings")
    assert boris.labels() == ["💛 Suggest a thank-you"]
    await boris.tap("💛 Suggest a thank-you")
    assert boris.latest_text().startswith("💛 Send a thank-you as it should read")

    await boris.send("🙏🙏")
    assert boris.latest_text() == "A thank-you needs words, not only emoji or signs."
    await boris.send("<b>Merci</b>  beaucoup")  # still waiting: sent again

    phrase = "&lt;b&gt;Merci&lt;/b&gt; beaucoup"
    assert boris.latest_text() == f"💛 Thanks! «{phrase}» will be added once it is approved."
    text, buttons = notice(boris, anna)
    assert text == f"💡 Boris suggests a thank-you:\n<blockquote>{phrase}</blockquote>"
    assert list(buttons) == ["✅ Add", "❌ Reject"]
    await anna.send("/settings")
    assert anna.labels() == ["💛 Suggest a thank-you", "📋 Review suggestions (1)"]

    await anna.tap_data(buttons["✅ Add"])

    assert anna.latest_text() == f"✅ Added, from Boris:\n<blockquote>{phrase}</blockquote>"
    assert anna.sent_to(BORIS) == [
        f"💛 Your thank-you «{phrase}» was added: it may now be picked when someone taps "
        "🙏 Thank you."
    ]
    calls = await anna.tap_data(buttons["❌ Reject"])  # changing one's mind is too late
    assert alert(calls) == "This suggestion was already added."


async def test_the_admin_reviews_suggestions_oldest_first(session_factory: SessionFactory) -> None:
    anna, boris = await admin_and_boris(session_factory)
    await suggest(boris, "Ta muchly", "Gracias amigo")

    await anna.send("/settings")
    await anna.tap("📋 Review suggestions (2)")
    assert (
        anna.latest_text() == "💡 Boris suggests a thank-you:\n<blockquote>Ta muchly</blockquote>"
    )
    await anna.tap("❌ Reject")
    assert anna.latest_text() == (
        "❌ Rejected, from Boris:\n<blockquote>Ta muchly</blockquote>\n\n📋 1 suggestion waiting."
    )
    await anna.tap("📋 Next suggestion")
    await anna.tap("✅ Add")

    # Nothing more waiting: no count, and no button to the next one.
    assert anna.latest_text() == "✅ Added, from Boris:\n<blockquote>Gracias amigo</blockquote>"
    assert anna.sent_to(BORIS) == [
        "Your thank-you «Ta muchly» was not added.",
        "💛 Your thank-you «Gracias amigo» was added: it may now be picked when someone taps "
        "🙏 Thank you.",
    ]
    await anna.send("/settings")
    assert anna.labels() == ["💛 Suggest a thank-you"]


async def test_only_the_admin_decides(session_factory: SessionFactory) -> None:
    anna, boris = await admin_and_boris(session_factory)
    await suggest(boris, "Gracias amigo")
    _, buttons = notice(boris, anna)

    for data in (buttons["✅ Add"], "rv"):  # a forged decision, and the review screen
        calls = await boris.tap_data(data)
        assert alert(calls) == "This suggestion no longer exists."
    await anna.send("/settings")
    assert anna.labels() == ["💛 Suggest a thank-you", "📋 Review suggestions (1)"]


async def test_a_few_suggestions_may_wait_at_once(session_factory: SessionFactory) -> None:
    _, boris = await admin_and_boris(session_factory)
    await suggest(boris, *(f"Thanks a lot {n}" for n in range(MAX_PENDING_SUGGESTIONS)))

    await boris.send("/settings")
    calls = await boris.tap("💛 Suggest a thank-you")

    assert alert(calls) == (
        f"You have {MAX_PENDING_SUGGESTIONS} suggestions waiting for approval. "
        "Suggest more once they are decided."
    )


async def test_cancelling_suggests_nothing(session_factory: SessionFactory) -> None:
    anna, boris = await admin_and_boris(session_factory)
    await boris.send("/settings")
    await boris.tap("💛 Suggest a thank-you")

    await boris.send("/cancel")
    await boris.send("Gracias amigo")  # no longer a suggestion

    assert boris.sent_to(ANNA) == []
    await anna.send("/settings")
    assert anna.labels() == ["💛 Suggest a thank-you"]


async def test_a_suggestion_waits_even_if_the_admin_blocked_the_bot(
    session_factory: SessionFactory,
) -> None:
    anna, boris = await admin_and_boris(session_factory, blocked_by=frozenset({ANNA.id}))

    await suggest(boris, "Gracias amigo")

    assert boris.latest_text() == "💛 Thanks! «Gracias amigo» will be added once it is approved."
    await anna.send("/settings")
    assert anna.labels() == ["💛 Suggest a thank-you", "📋 Review suggestions (1)"]


async def test_without_an_admin_there_is_nothing_to_set(session_factory: SessionFactory) -> None:
    boris = BotHarness(session_factory, BORIS)
    await boris.send("/settings")
    assert boris.latest_text() == "<b>⚙️ Settings</b>\n\nThere is nothing to set yet."

    calls = await boris.tap_data("sp")  # a button from when there was one

    assert alert(calls) == "Suggesting thank-yous is not available on this bot."
