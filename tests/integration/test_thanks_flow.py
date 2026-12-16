"""Thanking whoever ticked items off, from the buttons under their change message.

Anna's bot sends Boris the change message (one dispatcher in production, a recorder per
person here), so its buttons are read from Anna's recorder, and Boris taps them as
Telegram would send the tap: from that message.
"""

from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageReplyMarkup,
    EditMessageText,
    SendMessage,
)
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot_harness import ANNA, CAROL, BotHarness, Calls, join
from checklist_bot.domain.thank_you_phrases import THANK_YOU_PHRASES

type SessionFactory = async_sessionmaker[AsyncSession]


async def shared_list(
    session_factory: SessionFactory,
    list_type: str = "🛒 Shopping",
    name: str = "Groceries",
    *,
    blocked_by: frozenset[int] = frozenset(),
) -> tuple[BotHarness, BotHarness]:
    anna = BotHarness(session_factory, ANNA)
    await anna.send("/newlist")
    await anna.tap(list_type)
    await anna.send(name)
    await anna.send("Milk")
    boris = await join(session_factory, anna, blocked_by=blocked_by)
    await anna.tap("⬅️ Back")  # from inviting, back to the list
    return anna, boris


def change_message(author: BotHarness, member: BotHarness) -> tuple[int, dict[str, str]]:
    """The newest change message the author's bot sent the member: its ID, and its buttons'
    callback data by label."""
    [*_, message_id] = [
        message_id
        for (chat_id, message_id), text in author.telegram.messages.items()
        if chat_id == member.user.id and text.startswith("✏️")
    ]
    renders = [
        call
        for call in author.telegram.requests
        if isinstance(call, SendMessage | EditMessageText) and call.chat_id == member.user.id
    ]
    markup = renders[-1].reply_markup
    if not isinstance(markup, InlineKeyboardMarkup):
        return message_id, {}
    return message_id, {
        button.text: button.callback_data or "" for row in markup.inline_keyboard for button in row
    }


def thanks_received(sender: BotHarness, recipient: BotHarness) -> list[str]:
    return [text for text in sender.sent_to(recipient.user) if text.startswith(("💛", "💬"))]


def buttons_removed(calls: Calls) -> list[int | None]:
    return [
        call.message_id
        for call in calls
        if isinstance(call, EditMessageReplyMarkup) and call.reply_markup is None
    ]


def alert(calls: Calls) -> str | None:
    [answer] = [call for call in calls if isinstance(call, AnswerCallbackQuery)]
    assert answer.show_alert is True
    return answer.text


async def test_a_thank_you_is_shown_first_and_sent_as_shown(
    session_factory: SessionFactory,
) -> None:
    anna, boris = await shared_list(session_factory)
    await anna.send("Bread")  # nothing ticked yet: nothing to thank for
    assert change_message(anna, boris)[1] == {}

    await anna.tap("☐ Milk")
    change_id, buttons = change_message(anna, boris)
    assert list(buttons) == ["🙏 Thank you", "✍️ Write to @anna"]

    calls = await boris.tap_data(buttons["🙏 Thank you"], message_id=change_id)
    [preview] = [call for call in calls if isinstance(call, SendMessage)]
    assert preview.reply_parameters is not None
    assert preview.reply_parameters.message_id == change_id  # a reply to the change message
    assert thanks_received(boris, anna) == []  # nothing is sent before ✅ Send
    first = boris.latest_text()
    await boris.tap("🎲 Another language")
    shown = boris.latest_text()
    assert shown != first
    calls = await boris.tap_data(boris.button_data("✅ Send"), reply_to=change_id)

    [received] = thanks_received(boris, anna)
    assert received.startswith("💛 Boris thanks you for 🛒 <b>Groceries</b>:\n")
    assert received.removeprefix("💛 Boris thanks you for 🛒 <b>Groceries</b>:\n") in (
        THANK_YOU_PHRASES
    )
    assert shown == f"@anna will get:\n<blockquote>{received}</blockquote>"
    assert boris.latest_text() == f"✅ Sent to @anna:\n<blockquote>{received}</blockquote>"
    assert buttons_removed(calls) == [change_id]

    await anna.send("Jam")  # the change message grows, without the buttons back
    assert change_message(anna, boris) == (change_id, {})


async def test_a_message_of_ones_own_on_a_to_do_list(session_factory: SessionFactory) -> None:
    anna, boris = await shared_list(session_factory, "📝 To-do", "Chores")
    await anna.tap("☐ Milk")
    change_id, buttons = change_message(anna, boris)

    await boris.tap_data(buttons["✍️ Write to @anna"], message_id=change_id)
    assert boris.latest_text() == (
        "✍️ Write your message to @anna about 📝 <b>Chores</b>. Send /cancel to stop."
    )
    await boris.send("x" * 1001)
    assert "at most 1000" in boris.latest_text()  # still waiting: send it again
    calls = await boris.send("<b>You</b> rock")

    sent = "💬 Boris about 📝 <b>Chores</b>:\n&lt;b&gt;You&lt;/b&gt; rock"
    assert thanks_received(boris, anna) == [sent]
    assert boris.latest_text() == f"✅ Sent to @anna:\n<blockquote>{sent}</blockquote>"
    assert buttons_removed(calls) == [change_id]
    await boris.send("Water the plants")  # an item again, not another message
    assert thanks_received(boris, anna) == [sent]


async def test_writing_ones_own_from_a_thank_you_shown_and_cancelling(
    session_factory: SessionFactory,
) -> None:
    anna, boris = await shared_list(session_factory)
    await anna.tap("☐ Milk")
    change_id, buttons = change_message(anna, boris)
    await boris.tap_data(buttons["🙏 Thank you"], message_id=change_id)

    await boris.tap_data(boris.button_data("✍️ Write my own"), reply_to=change_id)
    assert boris.latest_text().startswith("✍️ Write your message to @anna")
    await boris.send("/cancel")

    assert boris.latest_text() == "Cancelled. Nothing was sent."
    assert thanks_received(boris, anna) == []
    assert change_message(anna, boris)[1] != {}  # nothing sent, so the buttons stay


async def test_someone_outside_the_list_cannot_thank_through_it(
    session_factory: SessionFactory,
) -> None:
    anna, boris = await shared_list(session_factory)
    await anna.tap("☐ Milk")
    _, buttons = change_message(anna, boris)
    carol = BotHarness(session_factory, CAROL, alongside=anna)
    await carol.send("/start")

    for label in buttons:
        calls = await carol.tap_data(buttons[label])
        assert alert(calls) == "This list no longer exists, or you are not a member of it."
    assert thanks_received(carol, anna) == []


async def test_a_thank_you_to_someone_who_blocked_the_bot(session_factory: SessionFactory) -> None:
    anna, boris = await shared_list(session_factory, blocked_by=frozenset({ANNA.id}))
    await anna.tap("☐ Milk")
    change_id, buttons = change_message(anna, boris)
    await boris.tap_data(buttons["🙏 Thank you"], message_id=change_id)

    calls = await boris.tap_data(boris.button_data("✅ Send"), reply_to=change_id)

    assert alert(calls) == "Couldn't reach @anna: they may have blocked the bot."
    assert buttons_removed(calls) == []
    assert boris.latest_text().startswith("@anna will get:")  # still there to try again
    calls = await boris.tap_data(boris.button_data("✅ Send"), reply_to=change_id)
    assert alert(calls) == "Couldn't reach @anna: they may have blocked the bot."  # tried again


async def test_a_message_to_someone_who_blocked_the_bot_names_them_safely(
    session_factory: SessionFactory,
) -> None:
    anna, boris = await shared_list(session_factory, blocked_by=frozenset({ANNA.id}))
    # Anna drops her username and takes a name that is HTML; her next update stores it.
    renamed = ANNA.model_copy(update={"username": None, "first_name": "<a href='x'>Tom & Jo</a>"})
    anna.user = renamed
    await anna.tap("☐ Milk")
    change_id, buttons = change_message(anna, boris)
    await boris.tap_data(buttons[f"✍️ Write to {renamed.first_name}"], message_id=change_id)

    await boris.send("Thanks!")

    assert boris.latest_text() == (
        "Couldn't reach &lt;a href='x'&gt;Tom &amp; Jo&lt;/a&gt;: they may have blocked the bot."
    )


async def test_a_change_message_sends_one_thank_you_however_it_is_tapped(
    session_factory: SessionFactory,
) -> None:
    anna, boris = await shared_list(session_factory)
    await anna.tap("☐ Milk")
    change_id, buttons = change_message(anna, boris)
    await boris.tap_data(buttons["🙏 Thank you"], message_id=change_id)
    first_send = boris.button_data("✅ Send")
    await boris.tap_data(buttons["🙏 Thank you"], message_id=change_id)  # a second one shown
    second_send = boris.button_data("✅ Send")
    async with boris.at_once():  # a double tap on ✅ Send
        await boris.tap_data(first_send, reply_to=change_id)
        calls = await boris.tap_data(first_send, reply_to=change_id)
    assert alert(calls) == "You already thanked @anna for these changes."

    refused = [
        (second_send, {"reply_to": change_id}),  # the other thank-you shown
        (buttons["🙏 Thank you"], {"message_id": change_id}),  # buttons from before
        (buttons["✍️ Write to @anna"], {"message_id": change_id}),
    ]
    for data, where in refused:
        calls = await boris.tap_data(data, **where)
        assert alert(calls) == "You already thanked @anna for these changes."
    assert len(thanks_received(boris, anna)) == 1
