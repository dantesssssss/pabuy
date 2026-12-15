"""Two or three people sharing a list, each in their own chat with the bot."""

import re

import pytest
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import User as TelegramUser
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bot_harness import ANNA, BORIS, CAROL, BotHarness, Calls
from checklist_bot.presentation.telegram.keyboards.checklists import SetItemDone
from checklist_bot.presentation.telegram.keyboards.members import LeaveList
from checklist_bot.presentation.telegram.texts import OPEN_A_LIST_FIRST

type SessionFactory = async_sessionmaker[AsyncSession]


async def anna_with_groceries(
    session_factory: SessionFactory, *, blocked_by: frozenset[int] = frozenset()
) -> BotHarness:
    anna = BotHarness(session_factory, ANNA, blocked_by=blocked_by)
    await anna.send("/newlist")
    await anna.tap("🛒 Shopping")
    await anna.send("Groceries")
    await anna.send("Milk")
    return anna


async def invite_link(owner: BotHarness) -> str:
    """Tap Invite on the members screen (opening it if needed) and return the link's token."""
    if "🔗 Invite someone" not in owner.labels():
        await owner.tap("👥 Members")
    calls = await owner.tap("🔗 Invite someone")
    [link_message] = [call for call in calls if isinstance(call, SendMessage)]
    match = re.search(r"https://t\.me/checklist_test_bot\?start=([\w-]+)", link_message.text)
    assert match, link_message.text
    return match.group(1)


async def join(
    session_factory: SessionFactory, owner: BotHarness, guest_user: TelegramUser = BORIS
) -> BotHarness:
    guest = BotHarness(session_factory, guest_user, alongside=owner)
    await guest.send(f"/start {await invite_link(owner)}")
    await guest.tap("✅ Join")
    return guest


def alert(calls: Calls) -> str | None:
    [answer] = [call for call in calls if isinstance(call, AnswerCallbackQuery)]
    assert answer.show_alert is True
    return answer.text


async def test_owner_invites_and_both_tick_off_the_same_list(
    session_factory: SessionFactory,
) -> None:
    anna = await anna_with_groceries(session_factory)
    token = await invite_link(anna)
    assert "<b>Groceries</b>" in anna.sent_to(ANNA)[-1]
    boris = BotHarness(session_factory, BORIS)

    await boris.send(f"/start {token}")
    assert "<b>@anna</b> invites you to the shopping list <b>Groceries</b>" in boris.latest_text()
    calls = await boris.tap("✅ Join")

    assert "☐ Milk" in boris.labels()
    assert any(
        isinstance(c, AnswerCallbackQuery) and c.text == "You joined Groceries." for c in calls
    )
    assert boris.sent_to(ANNA) == ["👥 Boris joined <b>Groceries</b>."]

    await boris.tap("☐ Milk")
    await anna.send("/lists")
    await anna.tap("🛒 Groceries · 1/1")
    await anna.tap("👁 Show done (1)")
    assert "☑ Milk · Boris" in anna.labels()


async def test_a_link_admits_one_person(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    token = await invite_link(anna)
    boris, carol = BotHarness(session_factory, BORIS), BotHarness(session_factory, CAROL)
    await boris.send(f"/start {token}")
    await carol.send(f"/start {token}")  # both see the invitation...
    await boris.tap("✅ Join")

    calls = await carol.tap("✅ Join")  # ...but only the first to join gets in

    assert alert(calls) == "This invitation has already been used. Ask for a new one."
    [reply] = await carol.send(f"/start {token}")
    assert isinstance(reply, SendMessage)
    assert "already been used" in reply.text


async def test_declining_leaves_the_link_usable(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    token = await invite_link(anna)
    boris = BotHarness(session_factory, BORIS)
    await boris.send(f"/start {token}")

    await boris.tap("No thanks")
    assert boris.latest_text() == "No problem, you did not join."

    await boris.send(f"/start {token}")
    await boris.tap("✅ Join")
    assert "☐ Milk" in boris.labels()


async def test_a_bad_link_and_the_owners_own_link(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    token = await invite_link(anna)

    [own] = await anna.send(f"/start {token}")
    assert isinstance(own, SendMessage)
    assert own.text.startswith("You are already a member of <b>Groceries</b>.")

    [bad] = await BotHarness(session_factory, BORIS).send("/start not-a-real-token")
    assert isinstance(bad, SendMessage)
    assert bad.text == "This invitation link is not valid. Ask for a new one."


async def test_removed_member_is_told_and_loses_access(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    boris = await join(session_factory, anna)
    await anna.send("/lists")
    await anna.tap("🛒 Groceries · 0/1")

    await anna.tap("👥 Members")
    await anna.tap("❌ Remove Boris")
    assert "will need a new invitation" in anna.latest_text()
    await anna.tap("❌ Yes, remove")

    assert "❌ Remove Boris" not in anna.labels()
    assert anna.sent_to(BORIS) == ["👥 @anna removed you from <b>Groceries</b>."]
    assert alert(await boris.tap("☐ Milk")) == "This item no longer exists."
    [reply] = await boris.send("Bread")
    assert isinstance(reply, SendMessage)
    assert "no longer exists" in reply.text


async def test_editor_leaves_and_the_owner_is_told(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    boris = await join(session_factory, anna)

    await boris.tap("👥 Members")
    assert "🔗 Invite someone" not in boris.labels()
    await boris.tap("🚪 Leave list")
    await boris.tap("🚪 Yes, leave")

    assert boris.latest_text().startswith("You left <b>Groceries</b>.")
    assert boris.sent_to(ANNA)[-1] == "👥 Boris left <b>Groceries</b>."


async def test_editor_renames_the_list(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    boris = await join(session_factory, anna)

    await boris.tap("✏️ Edit")
    assert "🗑 Delete list" not in boris.labels()
    await boris.tap("🏷 Rename")
    await boris.send("Weekly <shop>")

    assert "<b>Weekly &lt;shop&gt;</b>" in boris.latest_text()
    await anna.send("/lists")
    assert "🛒 Weekly <shop> · 0/1" in anna.labels()


async def test_deleting_a_shared_list_tells_members_even_if_one_blocked_the_bot(
    session_factory: SessionFactory,
) -> None:
    anna = await anna_with_groceries(session_factory, blocked_by=frozenset({BORIS.id}))
    await join(session_factory, anna)
    carol = await join(session_factory, anna, CAROL)
    await anna.send("/lists")
    await anna.tap("🛒 Groceries · 0/1")

    await anna.tap("✏️ Edit")
    await anna.tap("🗑 Delete list")
    calls = await anna.tap("🗑 Yes, delete")

    assert anna.latest_text().startswith("Deleted <b>Groceries</b>.")
    # Boris blocked the bot: his notice fails, but Anna sees no error and Carol is still told.
    assert not any(isinstance(c, AnswerCallbackQuery) and c.show_alert for c in calls)
    assert anna.sent_to(CAROL) == ["🗑 @anna deleted the list <b>Groceries</b>."]
    assert alert(await carol.tap("☐ Milk")) == "This item no longer exists."


async def test_owner_only_actions_refuse_forged_taps(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    boris = await join(session_factory, anna)
    invite = anna.button_data("🔗 Invite someone")  # Anna is still on the members screen
    mallory = BotHarness(session_factory, CAROL)

    assert alert(await boris.tap_data(invite)) == "Only the owner of a list can invite people."
    assert alert(await mallory.tap_data(invite)) == (
        "This list no longer exists, or you are not a member of it."
    )


async def test_member_names_are_escaped(session_factory: SessionFactory) -> None:
    """Telegram users choose their own names, so a name is untrusted text in HTML messages."""
    anna = await anna_with_groceries(session_factory)
    eve_user = TelegramUser(id=45, is_bot=False, first_name="<i>Eve</i> & co")

    eve = await join(session_factory, anna, eve_user)
    await anna.send("/lists")
    await anna.tap("🛒 Groceries · 0/1")
    await anna.tap("👥 Members")

    assert eve.sent_to(ANNA) == ["👥 &lt;i&gt;Eve&lt;/i&gt; &amp; co joined <b>Groceries</b>."]
    assert "• &lt;i&gt;Eve&lt;/i&gt; &amp; co" in anna.latest_text()


async def members_screen(bot: BotHarness) -> None:
    """Open Groceries' members screen afresh, as it is now."""
    await bot.send("/lists")
    await bot.tap("🛒 Groceries · 0/1")
    await bot.tap("👥 Members")


@pytest.mark.parametrize(
    ("who", "label"),
    [
        (ANNA, "🔗 Invite someone"),
        (ANNA, "❌ Remove Boris"),
        (BORIS, "🚪 Leave list"),
        (CAROL, "No thanks"),
    ],
)
async def test_a_button_tapped_while_naming_a_new_list_stops_the_naming(
    session_factory: SessionFactory, who: TelegramUser, label: str
) -> None:
    anna = await anna_with_groceries(session_factory)
    boris = await join(session_factory, anna)
    carol = BotHarness(session_factory, CAROL)
    await carol.send(f"/start {await invite_link(anna)}")  # Join / No thanks
    person = {ANNA.id: anna, BORIS.id: boris, CAROL.id: carol}[who.id]
    if person is not carol:
        await members_screen(person)

    await person.send("/newlist")
    await person.tap("🛒 Shopping")
    await person.tap(label)  # on the screen from before /newlist
    await person.send("Bread")

    await person.send("/lists")
    assert not any(button.startswith("🛒 Bread") for button in person.labels())


async def test_a_refused_button_still_stops_the_naming(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    token = await invite_link(anna)
    boris, carol = BotHarness(session_factory, BORIS), BotHarness(session_factory, CAROL)
    await boris.send(f"/start {token}")  # Boris waits; Carol uses the link first
    await carol.send(f"/start {token}")
    await carol.tap("✅ Join")

    await boris.send("/newlist")
    await boris.tap("🛒 Shopping")
    assert "already been used" in (alert(await boris.tap("✅ Join")) or "")
    await boris.send("Bread")

    await boris.send("/lists")
    assert not any(button.startswith("🛒 Bread") for button in boris.labels())


async def test_removed_while_renaming_the_next_text_does_not_hit_the_old_list(
    session_factory: SessionFactory,
) -> None:
    anna = await anna_with_groceries(session_factory)
    boris = await join(session_factory, anna)
    await boris.tap("✏️ Edit")
    await boris.tap("🏷 Rename")
    await members_screen(anna)
    await anna.tap("❌ Remove Boris")
    await anna.tap("❌ Yes, remove")

    await boris.send("Pantry")
    await boris.send("Bread")

    assert boris.latest_text() == OPEN_A_LIST_FIRST


async def test_the_other_members_see_a_trips_changes_in_one_message(
    session_factory: SessionFactory,
) -> None:
    anna = await anna_with_groceries(session_factory)  # Milk
    boris = await join(session_factory, anna)

    await anna.send("<b>Bread</b>\nJam")
    tick_milk = anna.button_data("☐ Milk")
    await anna.tap_data(tick_milk)
    await anna.tap_data(tick_milk)  # a double tap changes nothing, so it adds no line
    await anna.tap("✏️ Edit")
    await anna.tap("❌ Jam")
    await anna.tap("✔️ Done")
    await anna.tap("👁 Show done (1)")
    await anna.tap("🧹 Clear done")
    await anna.tap("✏️ Edit")
    await anna.tap("🏷 Rename")
    await anna.send("Pantry")

    assert anna.sent_to(BORIS) == [
        "✏️ @anna changed 🛒 <b>Pantry</b>:\n"
        "➕ added &lt;b&gt;Bread&lt;/b&gt;, Jam\n"
        "☑ ticked off Milk\n"
        "❌ removed Jam\n"
        "🧹 cleared 1 completed item\n"
        "🏷 renamed it from Groceries\n\n"
        "See the whole list with /lists."
    ]
    # Nobody is told about their own changes, and an unshared list tells no one.
    assert not any("changed" in text for text in anna.sent_to(ANNA))
    await boris.send("/newlist")
    await boris.tap("📝 To-do")
    await boris.send("Mine")
    await boris.send("Call mum")
    assert boris.sent_to(ANNA) == ["👥 Boris joined <b>Groceries</b>."]


async def test_a_tick_taken_back_at_once_reaches_no_one(session_factory: SessionFactory) -> None:
    anna = await anna_with_groceries(session_factory)
    tick_milk = anna.button_data("☐ Milk")
    await join(session_factory, anna)
    untick_milk = SetItemDone.unpack(tick_milk).model_copy(update={"done": False}).pack()

    async with anna.at_once():  # a tap on the wrong row, and another to set it back
        await anna.tap_data(tick_milk)
        await anna.tap_data(untick_milk)

    assert anna.sent_to(BORIS) == []

    async with anna.at_once():
        await anna.tap_data(tick_milk)
        await anna.tap_data(untick_milk)
        await anna.tap_data(tick_milk)

    assert anna.sent_to(BORIS) == [
        "✏️ @anna changed 🛒 <b>Groceries</b>:\n☑ ticked off Milk\n\nSee the whole list with /lists."
    ]


async def test_the_others_are_told_even_when_the_reply_to_the_author_fails(
    session_factory: SessionFactory,
) -> None:
    """Saved changes must reach the others even if answering the tap fails (too old)."""
    anna = await anna_with_groceries(session_factory)
    boris = await join(session_factory, anna)
    tick_milk = boris.button_data("☐ Milk")
    await boris.tap("👥 Members")
    leave = LeaveList.unpack(boris.button_data("🚪 Leave list"))
    hasty_boris = BotHarness(session_factory, BORIS, answers_fail=True)

    await hasty_boris.tap_data(tick_milk)
    await hasty_boris.tap_data(LeaveList(list_id=leave.list_id, confirmed=True).pack())

    digest, left = hasty_boris.sent_to(ANNA)
    assert "☑ ticked off Milk" in digest
    assert left == "👥 Boris left <b>Groceries</b>."


@pytest.mark.parametrize("parting", ["leaves", "is removed"])
async def test_someone_who_comes_back_gets_a_new_message_about_changes(
    session_factory: SessionFactory, parting: str
) -> None:
    """Editing the message from before they left would not notify them."""
    anna = await anna_with_groceries(session_factory)
    boris = await join(session_factory, anna)
    await anna.send("Eggs")
    if parting == "leaves":
        await boris.tap("👥 Members")
        await boris.tap("🚪 Leave list")
        await boris.tap("🚪 Yes, leave")
    else:
        await anna.tap("👥 Members")
        await anna.tap("❌ Remove Boris")
        await anna.tap("❌ Yes, remove")

    await boris.send(f"/start {await invite_link(anna)}")
    await boris.tap("✅ Join")
    await anna.send("/lists")
    await anna.tap("🛒 Groceries · 0/2")
    await anna.send("Bread")

    before, after = [text for text in anna.sent_to(BORIS) if text.startswith("✏️")]
    assert "Eggs" in before
    assert "Bread" not in before
    assert "Bread" in after
    assert "Eggs" not in after
