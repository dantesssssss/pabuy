"""Drive the production dispatcher as a Telegram user, with the Bot API replaced by a recorder.

Each ``BotHarness`` is one user talking to one dispatcher; its FSM state (e.g. the active
list) lives as long as the harness. Buttons are tapped by their label, so tests read like
what a person does.

Every flow test also enforces a rule from CLAUDE.md: Telegram is never called while the
bot holds the SQLite write lock. On each Bot API call the recorder tries to take that lock
from a second connection, and the harness fails the test if it could not.
"""

import asyncio
import re
import sqlite3
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from itertools import count
from typing import Any, cast

import aiosqlite
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import AiogramError, TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageText,
    GetMe,
    SendMessage,
    TelegramMethod,
)
from aiogram.methods.base import TelegramType
from aiogram.types import (
    CallbackQuery,
    Chat,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from aiogram.types import User as TelegramUser
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from checklist_bot.application.interfaces.deals import ItemMatcher
from checklist_bot.presentation.telegram.digests import ChangeDigests
from checklist_bot.presentation.telegram.dispatcher import create_dispatcher

ANNA = TelegramUser(id=42, is_bot=False, first_name="Anna", username="anna")
BORIS = TelegramUser(id=43, is_bot=False, first_name="Boris")
CAROL = TelegramUser(id=44, is_bot=False, first_name="Carol")
THE_BOT = TelegramUser(id=1, is_bot=True, first_name="Checklists", username="checklist_test_bot")

type Calls = list[TelegramMethod[Any]]


class TelegramUnavailableError(Exception):
    pass


class RecordingSession(BaseSession):
    """Records Bot API calls instead of sending them. ``getMe`` returns ``THE_BOT``,
    ``sendMessage`` the sent message with a new ID, and every other call None; all of them
    raise ``TelegramUnavailableError`` when created with ``fail=True``. Messages to the chats
    in ``blocked`` fail as if the user blocked the bot. With ``answers_fail=True``, answering a
    button tap fails as if the tap were too old. Errors queued in ``errors`` by method type
    are raised by the next calls of that type, one each.

    Before each call it probes the database's write lock (``_is_write_locked``). The probe
    takes that lock itself for a moment, so two probes at once (a reply and a background
    digest) would see each other: they take turns through ``probe_turn``, which recorders
    for the same database share.

    ``messages`` holds the text of every message sent, by chat and ID, with edits applied and
    without the ones deleted: what each chat shows now.

    Method signatures (including the ``timeout`` parameters) are fixed by aiogram's BaseSession.
    """

    def __init__(
        self,
        *,
        fail: bool = False,
        blocked: frozenset[int] = frozenset(),
        database: str | None = None,
        ids: Iterator[int] | None = None,
        answers_fail: bool = False,
        probe_turn: asyncio.Lock | None = None,
    ) -> None:
        super().__init__()
        self.probe_turn = probe_turn or asyncio.Lock()
        self.fail = fail
        self.blocked = blocked
        self.answers_fail = answers_fail
        self.errors: dict[type[TelegramMethod[Any]], list[AiogramError]] = {}
        self.requests: Calls = []
        self.messages: dict[tuple[int, int], str] = {}
        self._ids = count(1) if ids is None else ids
        self._database = database
        self.calls_while_write_locked: list[str] = []

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,  # noqa: ASYNC109
    ) -> TelegramType:
        self.requests.append(method)
        if self._database is not None:
            async with self.probe_turn:
                if await _is_write_locked(self._database):
                    self.calls_while_write_locked.append(type(method).__name__)
        if queued := self.errors.get(type(method)):
            raise queued.pop(0)
        if self.fail:
            raise TelegramUnavailableError
        if isinstance(method, AnswerCallbackQuery) and self.answers_fail:
            raise TelegramBadRequest(method=method, message="Bad Request: query is too old")
        if isinstance(method, SendMessage) and method.chat_id in self.blocked:
            raise TelegramForbiddenError(method=method, message="Forbidden: bot was blocked")
        if isinstance(method, GetMe):
            return cast(TelegramType, THE_BOT)
        if isinstance(method, SendMessage) and method.chat_id is not None:
            message_id = next(self._ids)
            self.messages[(int(method.chat_id), message_id)] = method.text
            chat = Chat(id=int(method.chat_id), type="private")
            sent = Message(
                message_id=message_id, date=datetime.now(UTC), chat=chat, text=method.text
            )
            return cast(TelegramType, sent)
        if isinstance(method, EditMessageText) and method.chat_id is not None and method.text:
            key = (int(method.chat_id), method.message_id or 0)
            if key in self.messages:
                self.messages[key] = method.text
        if isinstance(method, DeleteMessage):
            self.messages.pop((int(method.chat_id), method.message_id), None)
            return cast(TelegramType, True)
        return cast(TelegramType, None)

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        raise NotImplementedError
        yield b""  # makes this an async generator, like the base method

    async def close(self) -> None:
        pass


class FakeTime:
    """The monotonic clock and pauses of background work such as change digests, in seconds.
    A pause passes at once and moves the clock on to its end, unless time is held still
    (``stop``): then pauses wait until ``start``, so what happens meanwhile happens within a
    moment. ``at`` makes something happen at a given time, while a pause passes it."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self._running = asyncio.Event()
        self._running.set()
        self._planned: list[tuple[float, Callable[[], None]]] = []

    def clock(self) -> float:
        return self.now

    def at(self, moment: float, action: Callable[[], None]) -> None:
        self._planned.append((moment, action))

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        end = self.now + seconds
        # Let tasks already waiting to run see the time before this pause moves it on, as
        # they would in real time; otherwise a later task could overtake an earlier one.
        await asyncio.sleep(0)
        await self._running.wait()
        for planned in sorted((p for p in self._planned if p[0] <= end), key=lambda p: p[0]):
            self._planned.remove(planned)
            moment, action = planned
            self.now = max(self.now, moment)
            action()
        self.now = max(self.now, end)
        await asyncio.sleep(0)

    def stop(self) -> None:
        self._running.clear()

    def start(self) -> None:
        self._running.set()

    @property
    def running(self) -> bool:
        return self._running.is_set()


class BotHarness:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        user: TelegramUser = ANNA,
        *,
        telegram_fails: bool = False,
        blocked_by: frozenset[int] = frozenset(),
        answers_fail: bool = False,
        alongside: "BotHarness | None" = None,
        item_matcher: ItemMatcher | None = None,
        admin: TelegramUser | None = None,
    ) -> None:
        self.user = user
        self.chat = Chat(id=user.id, type="private")
        # One ID sequence for the user's messages and the bot's, as in a Telegram chat.
        self._ids = count(1)
        database = session_factory.kw["bind"].url.database
        self.telegram: RecordingSession = RecordingSession(
            fail=telegram_fails,
            blocked=blocked_by,
            database=database,
            ids=self._ids,
            answers_fail=answers_fail,
            probe_turn=None if alongside is None else alongside.telegram.probe_turn,
        )
        self.bot = Bot("123456:TEST", session=self.telegram)
        # Change digests go out in the background; their pauses pass at once (`FakeTime`) and
        # the harness waits for them after every update, so tests see the messages at once.
        # Pass another user's harness as `alongside` to share its digests, time and deal
        # search, as all users share one dispatcher in production. Without an `item_matcher`
        # the bot has no deal search, as on a server without a Gemini key. Without an `admin`
        # (ALERT_CHAT_ID), nobody can suggest thank-you phrases.
        if alongside is None:
            self.time = FakeTime()
            self.digests = ChangeDigests(clock=self.time.clock, sleep=self.time.sleep)
            self.item_matcher = item_matcher
            self.admin = admin
        else:
            self.time, self.digests = alongside.time, alongside.digests
            self.item_matcher = item_matcher or alongside.item_matcher
            self.admin = admin or alongside.admin
        self.dispatcher = create_dispatcher(
            session_factory=session_factory,
            change_digests=self.digests,
            item_matcher=self.item_matcher,
            admin_telegram_id=None if self.admin is None else self.admin.id,
        )

    async def send(
        self, text: str, *, chat: Chat | None = None, kind: str = "message", **extra: Any
    ) -> Calls:
        """Send a message as the user. Returns the Bot API calls the bot made in response.

        ``kind`` is the Update field carrying it (e.g. ``"business_message"``); ``extra`` goes
        to the Message.
        """
        message = self._message(text, chat=chat or self.chat, from_user=self.user, **extra)
        update = Update.model_validate({"update_id": next(self._ids), kind: message})
        return await self._feed(update)

    async def tap(self, label: str) -> Calls:
        """Tap the button with this label in the latest keyboard in the user's chat."""
        return await self.tap_data(self.button_data(label))

    async def tap_data(
        self, data: str, *, message_id: int | None = None, reply_to: int | None = None
    ) -> Calls:
        """Send a callback query with arbitrary data, as a (possibly modified) client can.

        ``message_id`` is the tapped message's ID, and ``reply_to`` that of the message it
        replies to, for handlers that use them; by default a new ID and no reply."""
        replied = None if reply_to is None else self._message("(earlier)", chat=self.chat)
        if replied is not None and reply_to is not None:
            replied = replied.model_copy(update={"message_id": reply_to})
        message = self._message("(bot message)", chat=self.chat, reply_to_message=replied)
        if message_id is not None:
            message = message.model_copy(update={"message_id": message_id})
        callback = CallbackQuery(
            id=str(next(self._ids)),
            from_user=self.user,
            chat_instance="test",
            message=message,
            data=data,
        )
        return await self._feed(Update(update_id=next(self._ids), callback_query=callback))

    @asynccontextmanager
    async def at_once(self) -> AsyncIterator[None]:
        """What happens inside comes within a moment, as two quick taps do: the background
        work's pauses, such as a change's undo window, end only afterwards."""
        self.time.stop()
        try:
            yield
        finally:
            self.time.start()
        await self.digests.flush()

    def sent_to(self, user: TelegramUser) -> list[str]:
        """The messages this harness's bot sent to another user's chat (notices), oldest
        first, as they read now: edits applied."""
        return [text for (chat_id, _), text in self.telegram.messages.items() if chat_id == user.id]

    def latest_text(self) -> str:
        return self._latest_render().text or ""

    def labels(self) -> list[str]:
        return [button.text for row in self._latest_markup().inline_keyboard for button in row]

    def button_data(self, label: str) -> str:
        for row in self._latest_markup().inline_keyboard:
            for button in row:
                if button.text == label and button.callback_data is not None:
                    return button.callback_data
        msg = f"No button {label!r}; the latest keyboard has {self.labels()}"
        raise AssertionError(msg)

    async def _feed(self, update: Update) -> Calls:
        already = len(self.telegram.requests)
        await self.dispatcher.feed_update(self.bot, update)
        if self.time.running:
            await self.digests.flush()
        if self.telegram.calls_while_write_locked:
            msg = (
                "Telegram was called inside an open write transaction: "
                f"{self.telegram.calls_while_write_locked}"
            )
            raise AssertionError(msg)
        return self.telegram.requests[already:]

    def _message(self, text: str, *, chat: Chat, **extra: Any) -> Message:
        return Message(
            message_id=next(self._ids), date=datetime.now(UTC), chat=chat, text=text, **extra
        )

    def _renders(self) -> list[SendMessage | EditMessageText]:
        """Messages the bot sent or edited in this user's own chat, oldest first."""
        return [
            call
            for call in self.telegram.requests
            if isinstance(call, SendMessage | EditMessageText) and call.chat_id == self.chat.id
        ]

    def _latest_render(self) -> SendMessage | EditMessageText:
        renders = self._renders()
        if not renders:
            msg = "The bot has not sent or edited any message in this chat"
            raise AssertionError(msg)
        return renders[-1]

    def _latest_markup(self) -> InlineKeyboardMarkup:
        """The keyboard of the newest message that still has one, as in a real chat.

        A new message without buttons (a notice, a link) leaves the keyboards above it
        tappable. An edit changes the tapped message, which ``tap()`` takes to be the newest
        one with a keyboard: it replaces that keyboard, or removes it if it has none.
        """
        keyboards: list[InlineKeyboardMarkup] = []
        for render in self._renders():
            if isinstance(render, EditMessageText) and keyboards:
                keyboards.pop()
            if isinstance(render.reply_markup, InlineKeyboardMarkup):
                keyboards.append(render.reply_markup)
        if not keyboards:
            msg = f"No message in this chat has buttons left; latest: {self.latest_text()!r}"
            raise AssertionError(msg)
        return keyboards[-1]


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
    session_factory: async_sessionmaker[AsyncSession],
    owner: BotHarness,
    guest_user: TelegramUser = BORIS,
    *,
    blocked_by: frozenset[int] = frozenset(),
) -> BotHarness:
    """The guest joins the list the owner has open, through an invitation link."""
    guest = BotHarness(session_factory, guest_user, alongside=owner, blocked_by=blocked_by)
    await guest.send(f"/start {await invite_link(owner)}")
    await guest.tap("✅ Join")
    return guest


async def _is_write_locked(database: str) -> bool:
    """Whether another connection holds the write lock, tested without waiting for it."""
    async with aiosqlite.connect(database, timeout=0, isolation_level=None) as connection:
        try:
            await connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return True
        await connection.execute("ROLLBACK")
        return False
