# Telegram integration

How the bot talks to Telegram, and the constraints the features must respect. Implemented
today: §1 (long polling), §2 (middlewares, per-user isolation, private-chat routing, the
`/start` router) and §8 (HTML escaping in the greeting). The rest describes the intended
design.

References: [Bot API](https://core.telegram.org/bots/api),
[Bot features](https://core.telegram.org/bots/features), [Bots FAQ](https://core.telegram.org/bots/faq),
[aiogram 3 docs](https://docs.aiogram.dev/).

## 1. Long polling

The bot fetches updates with `getUpdates` long polling. `main.py` calls
`Dispatcher.start_polling(bot)`, which:

1. Calls `getMe`. An invalid token raises `TelegramUnauthorizedError`; `main.py` logs a
   clear message and exits with code 1.
2. Loops on `getUpdates` with a timeout, dispatching each update to routers as a task.
3. Requests only the update types the registered handlers use
   (`resolve_used_update_types()`; aiogram 3.34 does this by default).
4. Stops gracefully on SIGINT/SIGTERM and closes the HTTP session.

Things to know:

- **One consumer per token.** A second process polling the same token gets
  `409 Conflict` (`TelegramConflictError`). This includes a stray local run, or the Claude
  Code `telegram` plugin if it is pointed at the same token (see SKILLS.md).
- **Polling and webhooks exclude each other.** If a webhook was ever set for the token,
  call `deleteWebhook` before polling.
- Telegram keeps unfetched updates for at most 24 hours. Use `drop_pending_updates` (via
  `bot.delete_webhook(drop_pending_updates=True)` before polling) if stale updates after
  downtime should be ignored.
- Long polling needs no public URL or TLS, so it suits a home server or a laptop. Switching
  to webhooks later only changes `main.py`; handlers stay the same.

## 2. Updates and routing

An `Update` carries exactly one event: `message`, `callback_query`, and so on. The
dispatcher feeds it through:

```text
outer middlewares → router filters → inner middlewares → handler
```

- **Routers:** one per feature module in `presentation/telegram/handlers/` (`start.py`
  today; later `lists.py`, `items.py`, `invitations.py`). Each module exposes
  `create_router()`, which `create_dispatcher()` includes. Order matters: the first
  matching handler wins.
- **Filters:** `CommandStart()`, `Command("lists")`, `F.text`, and `SomeCallback.filter()`
  for buttons.
- **Middlewares** (implemented): `DatabaseMiddleware` opens a session per update and
  provides the services, which commit before the handler replies. `UserMiddleware` runs for
  messages and callback queries only; it registers the sender and provides `current_user`
  (ARCHITECTURE.md §4).
- **Private chats only:** every router applies `F.chat.type == ChatType.PRIVATE` to its
  message handlers, and callback routers will filter on `F.message.chat.type`.
  `UserMiddleware` only registers senders of private-chat messages and button taps.
  Updates from groups, and business-account messages, fall through unhandled.
- **Isolation:** the dispatcher uses `SimpleEventIsolation`, so one user's updates in one
  chat are handled one at a time, while different users still run concurrently.

## 3. Inline keyboards

Lists are rendered as one message: a header text plus an inline keyboard with one button
per item.

```text
🛒 Groceries · 2/5 done
[ ☐ Milk        ]
[ ☐ Bread       ]
[ ☑ Eggs — Anna ]
[ ➕ Add ] [ 👁 Show done ] [ 🔄 ]
```

- Build keyboards with `InlineKeyboardBuilder` in `presentation/telegram/keyboards/`.
- Message text is limited to 4096 characters. Keep long lists readable by hiding completed
  items by default and paginating with ◀ ▶ buttons once a list exceeds roughly 20 to 30
  items. Telegram does not document a hard per-keyboard button limit; very large keyboards
  are rejected or become unusable.
- Button labels are plain text (no HTML), so they need no escaping. The message text does;
  see §8.

## 4. Callback queries

Tapping a callback button sends a `callback_query` carrying the button's `callback_data`.

- **64-byte limit.** Use aiogram `CallbackData` factories with short prefixes. aiogram packs
  a `UUID` as 32 hex characters, so `ItemAction(item_id=..., done=True)` packs to
  `it:<32 hex>:1`, which is 37 bytes. **Two UUIDs do not fit** (about 70 bytes), so carry the
  item ID only and derive the list from the item. `pack()` raises if the data exceeds
  64 bytes.
- **Set, don't toggle.** Encode the intended state (`done=1` or `done=0`) as the button was
  rendered, not "toggle". If two members tap at the same moment, or one user double-taps,
  both requests converge on the intended state instead of flipping it twice.
- **Always answer.** Call `callback.answer()` on every path, including errors. Until then
  the client shows a progress indicator. Use `callback.answer(text, show_alert=True)` for
  errors such as "You are no longer a member of this list".
- **Untrusted input.** Telegram warns that a modified client can send arbitrary
  `callback_data`. The handler passes the IDs to a service, which checks that the user is
  a member of the item's list before changing anything. Never rely on "the button was only
  shown to members".

## 5. Deep linking

Invitations use [deep links](https://core.telegram.org/bots/features#deep-linking):
`https://t.me/<bot_username>?start=<payload>`.

- The payload may be up to 64 characters from `A–Z a–z 0–9 _ -`. Invitation tokens from
  `secrets.token_urlsafe(32)` (43 characters) fit without further encoding.
- Opening the link opens a chat with the bot. A user who has never started the bot sees a
  **Start** button; pressing it sends `/start <payload>`. A user who already has the chat
  open also sends `/start <payload>` (some clients need one more tap).
- In aiogram: `CommandStart(deep_link=True)` matches `/start` with a payload, and the
  handler reads it from `CommandObject.args`. The existing `CommandStart()` handler in
  `start.py` matches `/start` **with or without** a payload, so the invitation router must
  be included **before** the start router. `aiogram.utils.deep_linking.create_start_link(bot, token)`
  builds the URL (it calls `getMe` once to learn the bot's username).
- The payload is only a lookup key. Never put list IDs or anything meaningful in it.

## 6. Invitation flow

```mermaid
sequenceDiagram
    autonumber
    actor O as Owner
    participant B as Bot
    actor I as Invitee

    O->>B: "Share" button on a list
    B->>B: check O is OWNER; create Invitation(token, expires_at)
    B-->>O: deep link t.me/<bot>?start=<token>
    O->>I: forwards the link (outside the bot)
    I->>B: opens link, presses Start → "/start <token>"
    B->>B: upsert User; look up the invitation
    alt valid, and I is not yet a member
        B-->>I: "Join list 'Groceries' shared by @owner?" [Accept] [Decline]
        I->>B: Accept (callback)
        B->>B: mark accepted (conditional update), insert ListMember(EDITOR)
        B-->>I: the list, rendered
        B-->>O: "@invitee joined Groceries" (if O has not blocked the bot)
    else expired / used / revoked / already a member
        B-->>I: short explanation, then the main menu
    end
```

**The bot cannot start a private conversation.** A bot can only message users who have
pressed **Start** in its chat, and it gets `403 Forbidden` (`TelegramForbiddenError`) if a
user blocks it. This is why invitations travel as links the owner forwards, and why both
people must have started the bot before they collaborate. Messages to other members
(join notices, change notifications) must tolerate `TelegramForbiddenError`: log it and
continue, never fail the acting user's request.

The confirmation step (Accept/Decline) guards against link previews or accidental taps
consuming a single-use invitation.

## 7. Message editing and synchronisation

### Editing your own view

After each action the handler edits the message the button belongs to, with
`edit_message_text` (header changed) or `edit_message_reply_markup` (keyboard only), rather
than sending a new message.

- Telegram returns `400 Bad Request: message is not modified` when the new content equals
  the old. Catch `TelegramBadRequest` and ignore that specific case.
- The message may have been deleted by the user, or may be impossible to edit. Fall back to
  sending a fresh list message.

### Keeping other members up to date

Each member has their own copy of the list message in their own chat. When Anna ticks
"Milk", Boris's message is stale until something updates it. Options:

| Option | How | Trade-off |
|--------|-----|-----------|
| **A. Live views** | Persist the last rendered list message per member: a `list_views` table `(list_id, user_id, chat_id, message_id, updated_at)`. After a committed change, edit every other member's view. | Always current. Needs one extra table; edits can fail (deleted message → drop the view row). |
| **B. Notifications** | Send other members a short message ("Anna ticked Milk"). | Simple, but noisy for shopping trips with many ticks. |
| **C. On-demand refresh** | A 🔄 button re-renders; the header shows "updated 2 min ago". | No extra state; the view can be stale. |

Recommendation: **A plus the 🔄 button from C**, with optional low-noise notifications (B)
only for joins and list deletion. Final choice is open (PROJECT_SPEC.md §7). Whatever is
chosen:

- Update other members **after the transaction commits**, never inside it.
- Respect rate limits. The Bots FAQ advises at most about one message per second to a
  single chat and about 30 per second overall. For a few members this only matters if
  ticks are coalesced badly; aiogram raises `TelegramRetryAfter` on HTTP 429.
- Render from the database each time, never from the old message's content.

## 8. Formatting and escaping

The bot is created with HTML parse mode (`presentation/telegram/bot.py`). List names, item
titles and usernames are user input: always escape them with `aiogram.html.quote()`, or
build messages with `aiogram.utils.formatting` (`Text`, `Bold`, ...), which produces safe
entities. Unescaped `<` or `&` in a title would break the message or inject markup.

## 9. Local development notes

- Use a separate bot (a separate @BotFather token) for development and production, so
  polling sessions never conflict.
- Both test accounts must press **Start** on the development bot before testing sharing.
