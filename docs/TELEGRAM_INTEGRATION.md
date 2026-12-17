# Telegram integration

How the bot talks to Telegram, and the constraints the features must respect. Implemented
today: §1 (long polling), §2 (routers, middlewares, isolation, conversation state, error
replies), §3 and §4 (keyboards and callbacks), §5 and §6 (deep links and invitations), §7
(editing your own view, and telling the other members about changes) and §8 (escaping).

References: [Bot API](https://core.telegram.org/bots/api),
[Bot features](https://core.telegram.org/bots/features), [Bots FAQ](https://core.telegram.org/bots/faq),
[aiogram 3 docs](https://docs.aiogram.dev/).

## 1. Long polling

The bot fetches updates with `getUpdates` long polling. `main.py` calls
`Dispatcher.start_polling(bot)`, which:

1. Calls `getMe`. A token Telegram rejects raises `TelegramUnauthorizedError`; `main.py`
   logs a clear message and exits with status 78, a configuration error, which systemd
   does not restart (DEPLOYMENT.md §1). A token revoked later, while the bot runs, is not
   caught: aiogram keeps retrying `getUpdates` and logs each failure.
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
  | `deals.py` | Deal search: the stores screen, the Deals screen of a shopping list, and its 🔔 Deal messages switches. Included even without a Gemini key, to refuse buttons left from before. |
  | `thanks.py` | The thanks buttons under change messages: a thank-you shown, sent, or a message of one's own (§7). |
  | `settings.py` | `/settings`; suggesting a thank-you phrase; the admin's ✅ Add / ❌ Reject and review screen, and their 📊 Dashboard button (§10). |
  | `items.py` | Item buttons, and **any other plain text**, which adds items. Must stay last. |

- **Filters:** `CommandStart()`, `Command("lists")`, `F.text`, FSM states, and
  `SomeCallback.filter()` for buttons.
- **Command menu:** on startup the dispatcher calls `set_my_commands` with `/lists`,
  `/newlist` and `/settings`, scoped to private chats, so Telegram suggests them next to the
  message field. With the admin dashboard on, the admin's own chat gets a **Dashboard** menu
  button instead of the command list (§10); with it off, the command list again.
- **Middlewares** (implemented): `DatabaseMiddleware` opens a session per update and
  provides the services, which commit before the handler replies. `UserMiddleware` runs for
  messages and callback queries only; it registers the sender and provides `current_user`
  (ARCHITECTURE.md §4). `abandon_pending_input`, an inner `callback_query` middleware,
  clears the conversation state before every button's handler (below).
- **Workflow data:** `create_dispatcher()` passes one `ChangeDigests` to the `Dispatcher`,
  and aiogram hands it to every handler with a `change_digests` parameter (§7).
- **Private chats only:** every router applies `F.chat.type == ChatType.PRIVATE` to its
  message handlers and `F.message.chat.type == ChatType.PRIVATE` to its callback handlers.
  `UserMiddleware` only registers senders of private-chat messages and button taps.
  Updates from groups, and business-account messages, fall through unhandled.
- **Isolation:** the dispatcher uses `SimpleEventIsolation`, so one user's updates in one
  chat are handled one at a time, while different users still run concurrently.

### Conversation state

Four pieces of per-user state live in aiogram's FSM, with the default in-memory storage:

- **Waiting for a list name.** Choosing a type in `/newlist` sets the state
  `NewListForm.name`, and **🏷 Rename** sets `RenameForm.name` (with the list's ID in the
  state data); the next plain text becomes the name. An invalid name keeps the
  state, so the user can simply try again. `/start`, `/lists` and `/newlist` clear it; any
  other command (such as `/cancel`) clears it with "Cancelled". Every button clears it too,
  before its handler runs and whether or not the handler succeeds
  (`middlewares/pending_input.py`; 🏷 Rename and the type buttons of `/newlist` then set
  their own), so after tapping an older message the next text adds items instead of naming
  a list.
- **Waiting for a message of one's own.** **✍️ Write** under a change message, or under a
  thank-you shown, sets `ThanksForm.text`, with the list, the person to thank and the change
  message in the state data. The next plain text is sent to them. A message that is empty
  or too long keeps the state. Commands and buttons clear it, as above.
- **Waiting for a phrase to suggest.** **💛 Suggest a thank-you** in `/settings` sets
  `SuggestForm.text`; the next plain text is the suggestion. A phrase that breaks the rules
  or is there already keeps the state. Commands and buttons clear it, as above.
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

Deal search, on shopping lists when the server has a Gemini key:
[ ☐ Milk · 🏷 2,79 zł ]   the cheapest offer running today
[ ☐ Bread             ]
[ 🏷 Deals (1) ]          "🏷 Find deals" until stores are chosen
[ ✏️ Edit ] [ 👥 Members ] [ ⬅️ Lists ]

Stores screen:                     Deals screen:
🏷 Deal search for 🛒 Groceries     🏷 Deals for 🛒 Groceries
Pick the stores you shop at…       At Lidl, Biedronka
(item names go to Google Gemini)   Milk
[ ✅ Lidl      ]                    • Lidl: Mleko 1 l — 2,79 zł (was 3,79 zł), until Sun 20.12
[ ✅ Biedronka ]                    No deals for Bread.
[ ⬜ Auchan    ] … Rossmann, Hebe   [ 🔔 Deal messages ]
[ 🏷 Show deals ] [ 🚫 Turn off ]  [ ⚙️ Stores ] [ ⬅️ Back ]
[ ⬅️ Back ]

Deal messages screen (from the Deals screen, or 🔕 Mute items under a new-deals message):
🔔 Deal messages for 🛒 Groceries
New-deals messages name the items marked 🔔. Tap an item to turn its messages off (🔕) or
back on, for everyone on the list. It keeps its 🏷 price and its offers on the Deals screen.
[ 🔔 Milk ] [ 🔕 Bread ]
[ 🔔 Coffee ]
[ ⬅️ Back ]
```

A switch is `SetDealMessages` with the item's ID only: the service finds the item's list,
checks under the list's lock that the item is still there and that the tapper is a member,
and tells the other members ("🔕 turned off deal messages for Bread") like any list change.
Back goes to the Deals screen.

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
  | Stores | 5 stores + Show deals + Turn off + Back |
  | Deal messages | 50 open items (`MAX_ACTIVE_ITEMS`) + Back |

  The Deals screen puts offers in the message text, so it is the one screen that could
  pass 4096 characters: it shows at most 3 offers per item, shortens long product names,
  and stops near 3600 characters with "…and deals for N more items".

  Completed items are hidden by default and are not capped, so only the most recently
  completed get buttons; the text then says so, and 🧹 Clear done stays reachable.
  Pagination with ◀ ▶ can replace these caps if they ever bite.
- **Remove** is a separate edit mode rather than a second button on each row: one button
  per row keeps titles readable on a phone, and a stray tap in normal mode can only tick.
- Deleting a list, removing a member and leaving a list ask for confirmation on a separate
  screen.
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
  | `ShowDeals` | `dv` | `list_id` | 35 bytes |
  | `DealStores` | `ds` | `list_id` | 35 bytes |
  | `SetDealStore` | `dw` | `list_id`, `store`, `watch` | 47 bytes |
  | `TurnOffDeals` | `dx` | `list_id` | 35 bytes |
  | `ShowDealMessages` | `dm` | `list_id` | 35 bytes |
  | `SetDealMessages` | `dn` | `item_id`, `on` | 37 bytes: the list comes from the item, as two UUIDs would not fit |
  | `Thank` | `ty` | `list_id`, `telegram_id`, `instead_of` (-1 = none) | 57 bytes: phrase numbers have at most 4 digits |
  | `SendThanks` | `tx` | `list_id`, `telegram_id`, `index` | 57 bytes |
  | `WriteThanks` | `tw` | `list_id`, `telegram_id`, `from_preview` | 54 bytes |
  | `SuggestPhrase` | `sp` | none | 2 bytes |
  | `ReviewPhrases` | `rv` | none (admin only) | 2 bytes |
  | `DecidePhrase` | `pr` | `phrase_id`, `approve` (admin only) | 37 bytes |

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
  handlers answer with an alert (§2 "Errors"). The exception is **🏷 Deals** on a list
  that changed since it was last matched: asking Gemini takes seconds, so the handler
  answers first ("🔎 Looking for deals…"), shows that text in the message, and replaces it
  with the Deals screen when the answer comes. Gemini failing is no error: the Deals screen
  says so and shows the deals found before. Any other error replaces "Looking for deals…"
  in the message, since the tap can no longer get an alert. The **⬅️ Back** button on that
  screen is handled once the search ends (one update per user at a time), and stays a way
  back should the bot restart meanwhile.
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

Membership notices go through `messaging.notify`, after the change is committed and after
the reply to the person who made it, in a `finally` block so a failed reply (a tap too old
to answer) cannot stop them: the other members when someone joins or leaves, the removed
member when removed, and all other members when the owner deletes a list. On HTTP 429 the
notice waits as told and is tried once more; any other aiogram error (blocked, never
started, a garbled response) is logged and skipped.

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
"Milk", Boris's message is stale until something updates it. The options considered:

| Option | How | Trade-off |
|--------|-----|-----------|
| **A. Live views** | Persist the last rendered list message per member: a `list_views` table `(list_id, user_id, chat_id, message_id, updated_at)`. After a committed change, edit every other member's view. | Always current. Needs one extra table; edits can fail (deleted message → drop the view row). |
| **B. Notifications** | Send other members a short message ("Anna ticked Milk"). | Simple, but noisy for shopping trips with many ticks. |
| **C. On-demand refresh** | A 🔄 button re-renders; the header shows "updated 2 min ago". | No extra state; the view can be stale. |

**Chosen: B, without the noise** (PROJECT_SPEC.md §7). Implemented in
`presentation/telegram/digests.py` (`ChangeDigests`):

- **One message per member, list and author.** The author's first change sends each other
  member a message ("✏️ @anna changed 🛒 Groceries:" and a line per change), so they get
  one notification. Further changes by the same author to the same list are added to that
  message by **editing** it, which Telegram does not notify about. A shopping trip makes one
  notification, not one per tick.
- **A moment to take a tap back.** Each change waits 2 seconds (`UNDO_WINDOW`), counted
  from its own tap, before it goes out. Ticking an item and unticking it again within that
  time (or the reverse), as after tapping the wrong row, takes both back: the others hear
  of neither. Only the author's own tap takes their change back, and only until someone
  else changes the item: another member setting it back is a change of their own, and
  after it the author's next tap is a change too (a tap that changes nothing does not
  count).
- **Taking a tap back later.** Set back after the window, while the message is still
  edited (before the author's pause), the tick or untick is taken out of the message
  instead of being followed by its reverse. The same rules apply: only the author's own
  tap, and only until someone else changes the item. Edits make no sound, so the others
  are not disturbed. A message left with nothing to say is deleted, and the author's next
  change sends a new one. The 🙏 Thank you buttons go once no tick is left.
- **A new message** starts when the author pauses for 10 minutes (`DIGEST_PAUSE`), after
  30 lines or 4096 characters, or when the old message cannot be edited (deleted, too old;
  the new one then carries the lines the old one never showed). Another author, or another
  list, has its own message.
- **Delivery in the background.** `report()` only records the change and returns; a task
  per message delivers it. Handlers call it as soon as the service returns, **before**
  replying to the author, so a slow or failing Telegram call never delays the author, and
  a failed reply to the author (say, a tap too old to answer) cannot keep the others from
  hearing of it. Requests about one message are at least a second apart
  (`EDIT_INTERVAL`), counted from the end of the previous one, as Telegram allows about one
  message a second per chat; the changes whose undo window ends meanwhile go out together
  in the next edit. Messages from several authors to one member are spaced separately, so
  several people ticking at once can still reach Telegram's limit; the delivery then waits
  as Telegram asks (below).
- **What is reported:** items added (up to five titles, then "and N more"), ticked,
  unticked and removed, completed items cleared, and the list renamed (with its previous
  name). Titles are escaped and cut to 60 characters, so a line always fits a message.
  Nothing is reported when nothing changed: a double tap, clearing when nothing is done,
  renaming to the same name, a tick set back within the undo window. Joins, leaving, removal and deletion keep their own notices
  (`messaging.notify`).
- **Who is told:** the services return the other members in `ListChange.notify`, never
  the author, and only after the change is committed.
- **Leaving, removal and deletion** drop what has not gone out yet (`ChangeDigests.forget`):
  a member who left or was removed hears nothing more about the list, and someone who comes
  back gets a new message rather than a silent edit of the old one. A deleted list's
  pending lines are dropped for everyone, so they cannot arrive after the deletion notice.
- **When Telegram says no:** on HTTP 429 (`TelegramRetryAfter`) the task waits as long as
  Telegram asks and tries again. Network trouble or a garbled response (any other
  `AiogramError`) is retried up to three times (`MAX_ATTEMPTS`). After that the lines go
  out with the author's next change if it comes before the pause; otherwise they are lost.
  "Message is not modified" on a retry means an earlier try went through, and counts as
  delivered. A member who blocked the bot is logged once and skipped until the author
  pauses, then tried again.
- **State** lives in memory, one `ChangeDigests` per dispatcher (workflow data, §2), like
  the FSM storage: after a restart the next change starts a new message. When the bot
  stops, aiogram first waits up to five seconds (`SHUTDOWN_GRACE_SECONDS`) for updates
  still being handled, then pending deliveries get another five seconds, enough for the
  changes still in their undo window, before they are cancelled. Times come from the
  monotonic clock, so a correction of the server's clock cannot hold notices back.
- **Thanking:** a message that reports a tick (on any list type) carries **🙏 Thank you**
  and **✍️ Write to …**, kept on later edits (`handlers/thanks.py`). 🙏 replies to the
  change message with the thank-you as the author will get it, in a random language, with
  **✅ Send**, **🎲 Another language** and **✍️ Write my own**. The buttons name the author
  by Telegram ID, and the service checks on every tap that both people are members of the
  list. A thank-you is sent with Boris's tap, not by the digest's background task. If the
  author blocked the bot, the tap's alert says so and the buttons stay.
- **One thank-you per change message**, kept by the bot rather than by the buttons:
  - `ChangeDigests.claim_thanks` records (member's chat, change message ID) before
    sending, and refuses a second claim for a week (`THANKS_MEMORY`). This covers a double
    tap, a second thank-you shown, and a replayed button. A delivery that fails gives the
    claim back. 🙏, 🎲 and ✍️ refuse up front once thanked.
  - ✅ Send needs the shown thank-you to be a reply to its change message, or it is refused
    as out of date.
  - Sending takes the buttons away from the change message, and `ChangeDigests.thanked`
    keeps later edits without them. An edit that was on its way with the buttons is
    followed by another removal.
  - A message that replaces a deleted one starts afresh: buttons only if its own lines
    report a tick.
- **Not done:** other members' open list messages are not edited (option A), and there is
  no 🔄 button (C). A member sees the current state by opening the list again; the notice
  says so ("See the whole list with /lists").
- **Known limit:** an edited digest stays where it was sent. If the member has used the bot
  since, newer messages sit below it, and the update is easy to miss until the pause
  starts a new message.

### New-deal messages

Not from the bot process: the daily job (`checklist-bot deals`) sends them, from its run at
noon (`DEAL_NOTICES_FROM`; a run before noon sends none), with a `Bot`
of its own on the same token, after it has closed the database, through
`messaging.notify` (best effort, as above). One message per member and list:

```text
🏷 New deals for 🛒 Groceries
Milk · Lidl: Mleko UHT 1 l — 2,79 zł (was 3,79 zł), until Sun 20.12 (and 1 more)
Coffee · Biedronka: Kawa ziarnista — 24,99 zł, from Thu 18.12 to Sun 21.12
[ 🏷 Show deals ] [ 🔕 Mute items ]
```

At most ten items, each with its cheapest new offer; the rest are counted. Items whose
messages a member muted are left out, and a list with only those sends none. **🏷 Show
deals** is the same `ShowDeals` callback as on the list, handled by the bot like any other
tap: it checks membership again and turns the message into the Deals screen. **🔕 Mute
items** turns it into the Deal messages screen (§ deals screens above) the same way.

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

## 10. The admin dashboard (Mini App)

The admin (`ALERT_CHAT_ID`) opens the dashboard with **📊 Dashboard** in `/settings` (an
inline button with `web_app`) or the menu button next to their message field
(`set_chat_menu_button` for their chat alone, set at startup; best effort, as they may
never have started the bot). Telegram opens `DASHBOARD_URL` in its in-app browser, on the
phone, in Telegram Desktop and on web.telegram.org.

- **The page** (`presentation/web/static/`) is static and holds no data. Telegram's
  `telegram-web-app.js` gives it `Telegram.WebApp.initData`, and its theme colours, which the
  page uses for light and dark mode.
- **Sign-in.** Every API request carries `Authorization: tma <initData>`. The bot checks the
  signature with its own token (`aiogram.utils.web_app.safe_parse_webapp_init_data`), that
  it was opened at most an hour ago, and that the user is the admin: 401 otherwise ("Close
  the dashboard and open it again from the bot"), 403 for anyone else. No cookies.
- **`GET /api/overview`** returns the usage totals, the thank-you phrases waiting (text and
  when suggested, not by whom), deal search (stores, the deals job's runs, Gemini requests
  per key number) and the bot's health as JSON. Besides those phrases, nothing people wrote
  is sent, and never a Gemini key.
- **`POST /api/phrases/{id}`** with `{"approve": true}` or `false` adds or rejects a
  suggestion through `ThanksService.decide`, as **✅ Add** and **❌ Reject** do in Telegram.
  The admin becomes `current_user` as `UserMiddleware` would make them, from the signed
  init data. After the commit the suggester is told with the same message (`notify`, best
  effort). 400 for a body without a true or false `approve`, 404 for an unknown ID, 409 if
  it was already decided (in Telegram, or by a second tap). No cookies, so another site
  cannot make the admin's browser send it.
- Every response has a Content-Security-Policy that allows scripts from the bot and
  `telegram.org` only, and `Cache-Control: no-store`. The page fills itself with
  `textContent`, never HTML.
- **Locally**, Telegram opens only https:// addresses, so a development bot's dashboard is
  not reachable from Telegram without a public address. The tests sign init data as
  Telegram does (`tests/telegram_init_data.py`) and drive the app over HTTP.
