# Telegram integration

How the bot talks to Telegram, and the constraints the features must respect. Implemented
today: §1 (long polling), §2 (routers, middlewares, isolation, conversation state, error
replies), §3 and §4 (keyboards and callbacks), §5 and §6 (deep links and invitations), §7
"Editing your own view" and membership notices, and §8 (escaping). The rest of §7, keeping
other members' open lists current, is the intended design for the next stage.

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

- **Routers:** one per feature module in `presentation/telegram/handlers/`. Each module
  exposes `create_router()`, which `create_dispatcher()` includes in this order (the first
  matching handler wins):

  | Router | Handles |
  |--------|---------|
  | `errors.py` | Exceptions raised by any handler (see "Errors" below). |
  | `invitations.py` | `/start <token>` from an invitation link, and the Invite, Join and decline buttons. Must come **before** `start` (§5). |
  | `start.py` | `/start` without a payload. |
  | `lists.py` | `/lists`, `/newlist`, the name while creating or renaming a list, and the list buttons. |
  | `members.py` | The members screen: remove a member, leave a list. |
  | `items.py` | Item buttons, and **any other plain text**, which adds items. Must stay last. |

- **Filters:** `CommandStart()`, `Command("lists")`, `F.text`, FSM states, and
  `SomeCallback.filter()` for buttons.
- **Command menu:** on startup the dispatcher calls `set_my_commands` with `/lists` and
  `/newlist`, scoped to private chats, so Telegram suggests them next to the message field.
- **Middlewares** (implemented): `DatabaseMiddleware` opens a session per update and
  provides the services, which commit before the handler replies. `UserMiddleware` runs for
  messages and callback queries only; it registers the sender and provides `current_user`
  (ARCHITECTURE.md §4). `abandon_pending_input`, an inner `callback_query` middleware,
  clears the conversation state before every button's handler (below).
- **Private chats only:** every router applies `F.chat.type == ChatType.PRIVATE` to its
  message handlers and `F.message.chat.type == ChatType.PRIVATE` to its callback handlers.
  `UserMiddleware` only registers senders of private-chat messages and button taps.
  Updates from groups, and business-account messages, fall through unhandled.
- **Isolation:** the dispatcher uses `SimpleEventIsolation`, so one user's updates in one
  chat are handled one at a time, while different users still run concurrently.

### Conversation state

Two pieces of per-user state live in aiogram's FSM, with the default in-memory storage:

- **Waiting for a list name.** Choosing a type in `/newlist` sets the state
  `NewListForm.name`, and **🏷 Rename** sets `RenameForm.name` (with the list's ID in the
  state data); the next plain text becomes the name. An invalid name keeps the
  state, so the user can simply try again. `/start`, `/lists` and `/newlist` clear it; any
  other command (such as `/cancel`) clears it with "Cancelled". Every button clears it too,
  before its handler runs and whether or not the handler succeeds
  (`middlewares/pending_input.py`; 🏷 Rename and the type buttons of `/newlist` then set
  their own), so after tapping an older message the next text adds items instead of naming
  a list.
- **The active list.** Opening, creating or changing a list remembers its ID
  (`presentation/telegram/active_list.py`). Plain text outside any state adds items to it;
  without one, the bot replies with how to open a list. Deleting the list, or losing access
  to it, forgets it.

Both are forgotten when the bot restarts, which costs the user one tap on `/lists`. The state
is a convenience only: every action still checks membership in the database. If restarts
become a nuisance, swap `MemoryStorage` for a persistent one; no handler changes.

### Errors

`handlers/errors.py` registers two error handlers:

- **`DomainError`** (invalid name, list not found, permission denied, list full): its message
  is written for users, and is shown as a callback alert (`show_alert=True`) or as a reply.
  Service methods raise before they commit, so nothing is half-saved.
- **Anything else** is logged with its traceback, and the user gets "Something went wrong.
  Check /lists to see what was saved before trying again." It does not just say "try
  again": the change may already be committed (when only the reply failed), and repeating
  it would add items twice.

Either way a tapped button's spinner stops, because the error reply answers the callback.
If the error reply itself fails (Telegram is down, or the tap is too old to answer), that
failure is logged and dropped.
## 3. Inline keyboards

Lists are rendered as one message: a short header text plus an inline keyboard with one
button per item (`presentation/telegram/keyboards/checklists.py`, `texts.py`).

```text
🛒 Groceries                       ✏️ Edit mode:
2 of 5 done                        [ ❌ Milk                    ]
Tap an item to tick it off…        [ ❌ Bread                   ]
[ ☐ Milk         ]                 [ 🏷 Rename ] [ 🗑 Delete list ]   delete: owner only
[ ☐ Bread        ]                 [ ✔️ Done                    ]
[ 👁 Show done (2) ]
[ ✏️ Edit ] [ 👥 Members ] [ ⬅️ Lists ]

Members screen, owner:             Members screen, editor:
👥 Groceries                       (same text)
👑 @anna, owner                    [ 🚪 Leave list ]
• Boris                            [ ⬅️ Back       ]
[ 🔗 Invite someone ]
[ ❌ Remove Boris   ]
[ ⬅️ Back           ]

With "Show done":
[ ☐ … open items … ]
[ ☑ Eggs · @anna  ]   the completer's name only on shared lists
[ ☑ Jam           ]
[ 🙈 Hide done ] [ 🧹 Clear done ]
```

- Item titles live in the buttons, not in the message text, so a list never approaches the
  4096-character message limit.
- **Keyboard size.** Telegram does not document a per-keyboard button limit, but rejects
  keyboards of more than about 100 buttons, and the fallback message would fail the same
  way. Every keyboard therefore has a fixed ceiling:

  | Keyboard | Buttons at most |
  |----------|-----------------|
  | Overview | 30 lists (`MAX_LISTS_PER_USER`) + New list |
  | List | 50 open items (`MAX_ACTIVE_ITEMS`) + 20 completed (`MAX_DONE_SHOWN`, most recent) + 5 controls |
  | Edit mode | 50 open + 20 completed + Rename + Delete list + Done |
  | Members | Invite + 9 editors (`MAX_MEMBERS_PER_LIST` is 10) + Back |

  Completed items are hidden by default and are not capped, so only the most recently
  completed get buttons; the text then says so, and 🧹 Clear done stays reachable.
  Pagination with ◀ ▶ can replace these caps if they ever bite.
- **Remove** is a separate edit mode rather than a second button on each row: one button
  per row keeps titles readable on a phone, and a stray tap in normal mode can only tick.
- Deleting a list, removing a member and leaving a list ask for confirmation on a separate
  screen.
- A 🔄 refresh button may come with live updates (§7).
- Button labels are plain text (no HTML), so they need no escaping. The message text does;
  see §8.

## 4. Callback queries

Tapping a callback button sends a `callback_query` carrying the button's `callback_data`.

- **64-byte limit.** Use aiogram `CallbackData` factories with short prefixes. aiogram packs
  a `UUID` as 32 hex characters and a `bool` as `0`/`1`. **Two UUIDs do not fit** (about 70
  bytes), so item buttons carry the item ID only and the service derives the list from the
  item. `pack()` raises if the data exceeds 64 bytes. The factories in use:

  | Class | Prefix | Fields | Largest packed size |
  |-------|--------|--------|---------------------|
  | `ShowLists` | `ls` | none | 2 bytes |
  | `NewList` | `ln` | `list_type` (empty = ask for a type) | 11 bytes |
  | `OpenList` | `lo` | `list_id`, `show_done`, `editing` | 39 bytes |
  | `SetItemDone` | `id` | `item_id`, `done`, `show_done` | 39 bytes |
  | `RemoveItem` | `ir` | `item_id` | 35 bytes |
  | `ClearDone` | `lc` | `list_id` | 35 bytes |
  | `DeleteList` | `ld` | `list_id`, `confirmed` | 37 bytes |
  | `RenameList` | `lr` | `list_id` | 35 bytes |
  | `ShowMembers` | `lm` | `list_id` | 35 bytes |
  | `CreateInvitation` | `mi` | `list_id` | 35 bytes |
  | `RemoveMember` | `mr` | `list_id`, `telegram_id`, `confirmed` | 54 bytes |
  | `LeaveList` | `ml` | `list_id`, `confirmed` | 37 bytes |
  | `AcceptInvitation` | `ia` | `token` | 46 bytes |
  | `DeclineInvitation` | `ix` | none | 2 bytes |

  `RemoveMember` names the member by Telegram ID (at most 16 digits) because a second UUID
  would not fit; the service looks the user up and checks they are a member of that list.
  `AcceptInvitation` carries the invitation token itself, so accepting re-checks the
  invitation from scratch and needs no stored state. The token is already in the chat as
  the `/start` message, so this exposes nothing new.

  View options (`show_done`, `editing`) travel in the callback data, so re-rendering after a
  tap needs no stored state.
- **Set, don't toggle.** Encode the intended state (`done=1` or `done=0`) as the button was
  rendered, not "toggle". If two members tap at the same moment, or one user double-taps,
  both requests converge on the intended state instead of flipping it twice. The service
  reads the item under the list's lock (DATABASE.md §5), so the second tap finds it done,
  changes nothing, and the first keeps the credit.
- **Always answer.** Call `callback.answer()` on every path, including errors. Until then
  the client shows a progress indicator. Handlers answer after rendering; the error
  handlers answer with an alert (§2 "Errors").
- **Untrusted input.** Telegram warns that a modified client can send arbitrary
  `callback_data`. The handler passes the IDs to a service, which checks that the user is
  a member of the item's list before changing anything. Never rely on "the button was only
  shown to members". A missing item and someone else's item get the same answer ("This item
  no longer exists."), so IDs cannot be probed. `test_forged_callback_for_another_users_item_is_refused`
  replays one user's button data as another user.

## 5. Deep linking

Invitations use [deep links](https://core.telegram.org/bots/features#deep-linking):
`https://t.me/<bot_username>?start=<payload>`.

- The payload may be up to 64 characters from `A–Z a–z 0–9 _ -`. Invitation tokens from
  `secrets.token_urlsafe(32)` (43 characters) fit without further encoding.
- Opening the link opens a chat with the bot. A user who has never started the bot sees a
  **Start** button; pressing it sends `/start <payload>`. A user who already has the chat
  open also sends `/start <payload>` (some clients need one more tap).
- In aiogram: `CommandStart(deep_link=True)` matches `/start` with a payload, and the
  handler reads it from `CommandObject.args`. The `CommandStart()` handler in `start.py`
  matches `/start` **with or without** a payload, so the invitation router is included
  **before** the start router (`dispatcher.py`). `aiogram.utils.deep_linking.create_start_link(bot, token)`
  builds the URL (it calls `getMe` once to learn the bot's username, then caches it).
- The payload is only a lookup key. Never put list IDs or anything meaningful in it.
  Anything that does not match a stored token hash gets "This invitation link is not
  valid." A user can type `/start <anything>` by hand, so the payload is untrusted input.

## 6. Invitation flow

**Implemented** in `handlers/invitations.py` and `MembershipService`.

```mermaid
sequenceDiagram
    autonumber
    actor O as Owner
    participant B as Bot
    actor I as Invitee

    O->>B: 👥 Members → 🔗 Invite someone
    B->>B: check O is OWNER; create Invitation(sha256(token), expires_at = now + 24h)
    B-->>O: separate message with t.me/<bot>?start=<token>
    O->>I: forwards the link (outside the bot)
    I->>B: opens link, presses Start → "/start <token>"
    B->>B: register I; look up the invitation by the token's hash
    alt I is already a member
        B-->>I: "You are already a member", then the list
    else valid
        B-->>I: "@owner invites you to the shopping list Groceries." [✅ Join] [No thanks]
        I->>B: ✅ Join (callback carrying the token)
        B->>B: check again; caps; mark accepted (conditional update); insert ListMember(EDITOR); commit
        B-->>I: the list, rendered in place of the invitation
        B-->>O: "👥 Invitee joined Groceries", to every other member, best effort
    else unknown / expired / used
        B-->>I: short explanation ("…has expired. Ask for a new one.")
    end
```

**The bot cannot start a private conversation.** A bot can only message users who have
pressed **Start** in its chat, and it gets `403 Forbidden` (`TelegramForbiddenError`) if a
user blocks it. This is why invitations travel as links the owner forwards, and why both
people must have started the bot before they collaborate. Messages to other members
(join notices, change notifications) must tolerate `TelegramForbiddenError`: log it and
continue, never fail the acting user's request.

The confirmation step (Join / No thanks) guards against link previews or accidental taps
consuming a single-use invitation. Declining records nothing, so the link stays usable.

Membership notices go through `messaging.notify`, after the change is committed: the other
members when someone joins or leaves, the removed member when removed, and all other
members when the owner deletes a list. Any `TelegramAPIError` (blocked, never started) is
logged and skipped.

## 7. Message editing and synchronisation

### Editing your own view

**Implemented** in `presentation/telegram/messaging.py` (`edit_or_send`). After each button
tap the handler edits the message the button belongs to with `edit_message_text`, which
replaces text and keyboard together (the header's progress line changes on most taps).

- Telegram returns `400 Bad Request: message is not modified` when the new content equals
  the old (for example a double tap on the same item). That case is ignored.
- The message may have been deleted by the user, be too old to edit, or be inaccessible.
  Any other `TelegramBadRequest` is logged and a fresh message is sent instead.
- Adding items by text sends a new list message on purpose, so the list sits below what the
  user typed. The older list message is left as it is.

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

All message text is built in `presentation/telegram/texts.py`, which escapes every user
value; `test_user_text_is_escaped_in_messages` checks a list named `<b>Tom & Jerry</b>`.
Error replies to messages go through `html.quote` as well, so a future error that quotes
the user's input stays safe. Button labels and callback alerts are plain text and are not
escaped.

## 9. Local development notes

- Use a separate bot (a separate @BotFather token) for development and production, so
  polling sessions never conflict.
- Both test accounts must press **Start** on the development bot before testing sharing.
