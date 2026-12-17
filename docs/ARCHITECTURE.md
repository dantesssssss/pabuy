# Architecture

The application uses a layered architecture inspired by Clean Architecture, sized for a
small bot: four layers, a rule about which way imports may point, and no extra machinery
such as DI containers, command buses or generic base repositories.

## 1. Layers

```text
src/checklist_bot/
├── main.py              composition root: builds everything and starts polling, or runs
│                        the daily leaflet import (`checklist-bot deals`)
├── config/              typed settings (pydantic-settings)
├── presentation/        Telegram adapter (aiogram) and the admin dashboard
│   ├── telegram/
│   │   ├── bot.py           Bot factory
│   │   ├── dispatcher.py    Dispatcher factory; registers middlewares and routers
│   │   ├── handlers/        routers: parse input → call service → render
│   │   │   ├── errors.py        DomainError → alert or reply; anything else → logged
│   │   │   ├── invitations.py   /start <token>, invite, join, decline
│   │   │   ├── start.py         /start greeting
│   │   │   ├── lists.py         /lists, /newlist, open, rename, clear done, delete
│   │   │   ├── members.py       members screen, remove a member, leave
│   │   │   ├── deals.py         deal search: stores screen, Deals screen
│   │   │   ├── thanks.py        thanking whoever ticked items off
│   │   │   ├── settings.py      /settings, suggesting thank-you phrases, the admin's review
│   │   │   └── items.py         add (plain text), tick/untick, remove
│   │   ├── keyboards/
│   │   │   ├── checklists.py    CallbackData factories and list keyboards
│   │   │   ├── members.py       members and invitation keyboards
│   │   │   ├── deals.py         stores and Deals screen keyboards
│   │   │   ├── thanks.py        thanks buttons on change messages and thank-yous shown
│   │   │   └── settings.py      settings, suggestion and review keyboards
│   │   ├── middlewares/
│   │   │   ├── database.py      session per update; builds services
│   │   │   ├── user.py          registers the sender; provides current_user
│   │   │   └── pending_input.py any button abandons a half-finished /newlist or rename
│   │   ├── texts.py         message text, with user input escaped
│   │   ├── messaging.py     edit_or_send; notify (best-effort notices to other members)
│   │   ├── digests.py       ChangeDigests: one edited message per member, list and author
│   │   ├── deal_notices.py  new-deal messages, sent by the daily job
│   │   ├── health.py        health page on 127.0.0.1 for the server's monitoring
│   │   └── active_list.py   the list plain text adds to (FSM data)
│   └── web/             the admin dashboard, a Telegram Mini App served on 127.0.0.1
│       ├── dashboard.py     aiohttp app: the page, /api/overview, /api/phrases/{id};
│       │                    session per request
│       ├── auth.py          who opened it: init data Telegram signed with the bot's token
│       ├── problems.py      RecentProblems: the last warnings and errors, in memory
│       └── static/          index.html, dashboard.js, dashboard.css
├── application/         use cases
│   ├── interfaces/
│   │   ├── clock.py         Clock type + utc_now
│   │   ├── repositories.py  repository Protocols (User, Checklist, Item, Invitation, Deal,
│   │   │                    Dashboard)
│   │   ├── deals.py         LeafletSource, OfferExtractor, ItemMatcher and their errors
│   │   └── unit_of_work.py  UnitOfWork Protocol (commit)
│   ├── read_models.py   ChecklistView, MembersView, ListChange, ...: what screens show
│   └── services/
│       ├── user_service.py        UserService.ensure_registered
│       ├── checklist_service.py   ChecklistService: lists and items
│       ├── membership_service.py  MembershipService: invitations, joining, leaving, removing
│       ├── thanks_service.py      ThanksService: who may be thanked, which thank-you;
│       │                          phrases users suggest and the admin decides on
│       ├── leaflet_import_service.py  LeafletImportService: the daily leaflet import
│       ├── deal_service.py        DealService: a list's stores, matching items with
│       │                          offers, new-deal messages
│       ├── dashboard_service.py   DashboardService: totals, deal search and Gemini use
│       │                          for the admin's dashboard
│       └── access.py              membership checks and the list cap, shared by services
├── domain/              business concepts and rules, framework-free
│   ├── entities/            User, Checklist, ListMember, ListItem, Invitation, Leaflet, Offer,
│   │                        DealRun, ThankYouPhrase; thanks.py: what a message of one's own
│   │                        may be
│   ├── enums/               ListType, MemberRole, Store, PhraseStatus
│   ├── exceptions/          DomainError hierarchy
│   └── thank_you_phrases.py the thank-yous, one per language, picked at random
└── infrastructure/      technical implementations
    ├── deals/
    │   ├── gazetkowo.py     GazetkowoSource: leaflets and their page images from gazetkowo.pl
    │   └── gemini.py        GeminiClient (REST, paced, retried), GeminiOfferExtractor,
    │                        GeminiItemMatcher, GeminiUsage (requests per key number)
    └── persistence/
        ├── database.py      async engine and session factory
        ├── unit_of_work.py  SqlAlchemyUnitOfWork
        ├── models/          Base, UtcDateTime type, and a model per table
        ├── repositories/    SqlAlchemy{User,Checklist,Item,Invitation,Deal,Dashboard}Repository
        └── migrations/      Alembic environment and revisions
```

| Layer | Responsibility | May import | Must not import |
|-------|----------------|------------|-----------------|
| **Domain** | Entities, value types and enums; invariants such as "a completed item records who completed it and when" and "only owners manage members". Raises `DomainError` subclasses. | Standard library | aiogram, SQLAlchemy, Alembic, pydantic-settings, any other project layer |
| **Application** | One service method per use case: loads entities through repository protocols, asks the domain to perform the change, persists it. Defines the protocols it needs in `interfaces/`. | Domain | aiogram, SQLAlchemy, infrastructure, presentation |
| **Infrastructure** | SQLAlchemy models, repositories mapping models ↔ entities, the engine, migrations. | Domain, application (to implement its protocols), config | aiogram, presentation |
| **Presentation** | aiogram routers, filters, keyboards, message text, middlewares; the admin dashboard's web app (`web/`). Translates Telegram updates and dashboard requests into service calls and results into messages and JSON. | Application, domain (enums, exceptions); middlewares, `dispatcher.py` and `web/dashboard.py` may also import infrastructure for wiring | In `handlers/`: SQLAlchemy, infrastructure |
| **Composition root** (`main.py`) | Loads settings, creates the engine, bot and dispatcher (with a Gemini item matcher when a key is set), starts polling, disposes resources. For `checklist-bot deals` it builds the leaflet import and the list matching instead, runs them once, and then sends the new-deal messages through a bot of its own. | Everything | n/a |

`tests/unit/test_architecture.py` checks the "must not import" column statically on every
test run.

## 2. Dependency direction

```mermaid
flowchart LR
    main[main.py<br/>composition root] --> presentation
    main --> infrastructure
    main --> config
    presentation[presentation<br/>aiogram] --> application
    infrastructure[infrastructure<br/>SQLAlchemy] --> application
    application --> domain
    presentation -. middlewares only .-> infrastructure
```

Dependencies point inward, toward the domain. The application layer owns the repository
protocols and infrastructure implements them, so persistence depends on use cases rather
than the other way around.

Middlewares are allowed to reach into infrastructure because they are the per-update
composition point: they open a session and construct repositories and services. Keeping
that in one place keeps handlers free of SQLAlchemy.

## 3. Where business logic belongs

| Kind of logic | Location | Example |
|---------------|----------|---------|
| Invariants of a single entity | Domain entity method | `ListItem.set_completed(completed, by=, at=)` sets or clears `completed_by` and `completed_at` together |
| Rules spanning entities or needing data | Application service | "the actor must be a member of the item's list"; "a list holds at most 50 open items" |
| Persistence and queries | Infrastructure repository | load a list with its items; save a new member |
| Telegram parsing, rendering, keyboards | Presentation | build the checklist keyboard; escape item titles for HTML |
| Wiring | `main.py`, middlewares | create engine, open session, build services |

If a handler contains an `if` about roles, membership or item state, that logic belongs in
a service or the domain.

## 4. How a Telegram update travels through the application

Every update passes through the same chain, registered in `create_dispatcher()`:

```text
aiogram built-ins: ErrorsMiddleware → UserContextMiddleware (event_from_user, event_chat)
                   → FSMContextMiddleware (per user+chat lock from SimpleEventIsolation)
ours, every update: → DatabaseMiddleware (session; user_service, checklist_service,
                                          membership_service)
messages and button taps only:
                   → UserMiddleware (private chats: ensure_registered → current_user)
                   → routers; button taps: abandon_pending_input (clears the FSM state)
                   → handler(message, state, current_user, checklist_service, ...)
```

`/start` (implemented) is the simplest case: `UserMiddleware` has already registered or
refreshed and committed the user, so the handler only renders the greeting. If sending the
greeting fails, the registration stays saved.

A richer flow: a member taps an item button to tick it off (`handlers/items.py`,
`set_item_done`).

```mermaid
sequenceDiagram
    autonumber
    participant TG as Telegram
    participant DP as aiogram Dispatcher
    participant MW as Middlewares
    participant H as Handler (items router)
    participant S as ChecklistService
    participant D as Domain (ListItem)
    participant R as Repositories (SQLAlchemy)

    TG->>DP: getUpdates returns callback_query (data "id:<item hex>:1:0")
    DP->>MW: DatabaseMiddleware, UserMiddleware
    MW->>MW: open AsyncSession; build ChecklistService; resolve current_user
    MW->>H: handler(callback, callback_data, state, current_user, checklist_service)
    H->>S: set_item_completed(actor, item_id, completed=True)
    S->>R: load item; load the actor's membership of its list
    S->>S: no item or no membership → raise ItemNotFoundError
    S->>D: item.set_completed(True, by=actor.id, at=now)
    Note over S,R: only if that changed the item
    S->>R: save item; bump the list's updated_at
    S->>S: uow.commit()
    S-->>H: list_id
    H->>S: view(actor, list_id)
    S-->>H: ChecklistView (list, role, items, members)
    H->>TG: edit_message_text (header and keyboard)
    H->>TG: answer_callback_query
    MW->>MW: close session
```

A `DomainError` raised at any step reaches the error handler in `handlers/errors.py`, which
answers the callback with an alert. Nothing was committed, so nothing needs undoing.

Notes:

- **Session and transaction:** one `AsyncSession` per update, opened by
  `DatabaseMiddleware` and closed when the update is done. Each service method that changes
  data commits through `UnitOfWork.commit()` once its changes are complete, **before** the
  handler talks to Telegram. A failed reply therefore never undoes saved data, and the SQLite
  write lock is never held during network I/O. Handlers and repositories never commit;
  repositories `flush()` so constraint errors surface at the call site. If a service raises
  before committing, its changes are discarded when the session closes. A write statement
  takes SQLite's write lock even when it matches no rows, so a service that issued one
  commits even if nothing changed (`clear_completed` and `set_item_completed`, found in code
  review). The test
  harness enforces this rule: every flow test fails if Telegram is called while the
  database is write-locked.
- **Errors:** handlers do not catch exceptions. The `errors` router shows a `DomainError`'s
  message as a callback alert or a reply; other exceptions are logged and produce a generic
  "Something went wrong" (TELEGRAM_INTEGRATION.md §2).
- **Notifying other members** happens after the commit, from the handler, with the users
  a service returns in a `ListChange`, and so that a failed reply to the acting user
  cannot cost the others their notice. Item changes and renames go through
  `ChangeDigests.report`, called before the reply; it only records them and delivers in a
  background task. Membership notices go through `messaging.notify`, in a `finally` after
  the reply, so the acting user does not wait for them. Both are best effort: a failed
  notice is logged and never fails the acting user's request. See
  [TELEGRAM_INTEGRATION.md](TELEGRAM_INTEGRATION.md) §7.

## 5. Dependency injection

The project uses no DI framework. Dependencies are passed in three ways:

1. **Constructors:** `main.py` builds the engine and session factory and hands the factory
   to `create_dispatcher()`, which passes it to `DatabaseMiddleware`. Services receive
   repository protocols, a `UnitOfWork` and a `Clock` through their constructors, so unit
   tests use simple in-memory fakes and a fixed clock.
2. **Middleware data:** `DatabaseMiddleware` puts the per-update services into `data`
   (`user_service`, `checklist_service`, `membership_service`, and `deal_service`, which is
   None without a Gemini key), and `UserMiddleware` adds
   `current_user`. aiogram
   passes each value to a handler whose signature names it.
3. **Workflow data** (keyword arguments to `Dispatcher(...)`): `create_dispatcher()` passes
   one `ChangeDigests`, which must outlive single updates because it remembers which message
   to edit. It belongs to the dispatcher, not the module, so every test harness gets its
   own.

The admin dashboard is not driven by updates: `web/dashboard.py` opens a session per
request and builds `DashboardService` itself, as `DatabaseMiddleware` does per update. To
decide on a thank-you phrase it also builds `UserService` and `ThanksService`, gets the
admin as a `User` the way `UserMiddleware` does (`ensure_registered`, from the signed init
data), and tells the suggester through the bot it was given, after the commit.
`main.py` gives it the session factory, the bot token, the admin and what it reports about
the process (`BotProcess`: start time, `PollingHealth`, `RecentProblems`, the deployed
version).

When a new service is added, `DatabaseMiddleware` constructs it next to `UserService`. If
that list grows long, move the construction into a small `build_services(session)` function;
there is no need for a container. A service that no update uses, such as
`LeafletImportService` for `checklist-bot deals`, is built in `main.py` for its command.

## 6. Design decisions

| Decision | Rationale |
|----------|-----------|
| Domain entities are plain dataclasses, separate from ORM models; repositories map between them. | Keeps the domain free of SQLAlchemy, as required. The cost is some mapping code, acceptable for five entities. SQLAlchemy imperative mapping of dataclasses would avoid the duplication but has subtler behaviour. |
| Repository protocols are added with their entities, not ahead of them. | No speculative interfaces. |
| Session per update in `DatabaseMiddleware`; services commit through a `UnitOfWork` protocol. **Implemented.** | Saved data must not depend on whether a Telegram reply succeeds, and the SQLite write lock must not be held during network calls. Both happened when the middleware wrapped the whole handler in one transaction (found in code review; `test_registration_survives_a_failed_reply` guards it). Committing in the service also gives a natural point to notify other members afterwards. |
| `SimpleEventIsolation` on the dispatcher. | Updates from one user in one chat are processed one at a time, so a double `/start` cannot insert the user twice and a double tap cannot race. The lock lives in process memory, which is correct for a single polling process. |
| Users are registered in a middleware, not in the `/start` handler, from private-chat messages and button taps only. | Every handler gets `current_user`, and stored names stay current for "completed by" without each handler doing it. Cost: one indexed `SELECT` per message or tap; a write only when the profile changed. Other update types are excluded because they can name people who never started the bot (e.g. a connected business account's customers). |
| Registration is not safe against two bot processes inserting the same new user at once. | Long polling allows one process per token, and `SimpleEventIsolation` serialises one user's updates within it. Revisit (upsert, or retry on `IntegrityError`) if the bot ever runs as several webhook replicas. |
| Handler modules expose `create_router()`, not a module-level `router`. | An aiogram router can be attached to only one parent, so a module-level router breaks a second `create_dispatcher()` call (tests do this). |
| One `ChecklistService` for lists and items, not an `ItemService` beside it. | Every item operation starts with the same membership check on the item's list, and adding items needs the list's cap. |
| A separate `MembershipService` for invitations and members; shared checks in `services/access.py`. | Membership has its own repository (invitations) and rules, and `ChecklistService` would otherwise outgrow one screen. The two services share `require_membership` and the per-user list cap as plain functions rather than a base class. |
| A service that checks what it reads against a cap or a state locks the list first (`ChecklistRepository.lock`), then reads. | Members act at the same moment. Read first, and two requests can both see room for the last item or member, or both find an item unticked and the later one takes the credit (found in code review; `test_concurrency.py`). The lock is part of the repository protocol, not the unit of work, because on PostgreSQL it is a row lock on the list. |
| Invitation tokens are stored as SHA-256 hashes; the Join button carries the token. | A leaked database cannot be used to join lists. Carrying the token (46 bytes) means accepting re-checks everything from scratch, with no state between the `/start` message and the tap. |
| `RemoveMember` callbacks name the member by Telegram ID. | Two UUIDs do not fit in 64 bytes. The service resolves the ID and checks membership of that list, so a forged ID can only name a user who is not a member (→ "no longer a member"). |
| Item changes reach other members as one edited message per member, list and author (`ChangeDigests`), kept in memory and delivered by background tasks. | The user chose notifications (option B) over editing members' open lists. Editing the digest instead of sending a message per tick keeps a shopping trip to one notification; keeping it in memory needs no table, and losing it on restart only means the next change starts a new message. Delivering in the background (found in code review) keeps the author's taps fast, gathers bursts into one edit, and lets a delivery wait out HTTP 429 instead of losing the last line. Each change waits 2 seconds before it goes out (`UNDO_WINDOW`), at the user's request, so a tick set straight back reaches no one; the cost is that the others hear of every change 2 seconds later. |
| Thanking from the change message: its buttons name the author by Telegram ID, 🙏 shows the thank-you as a reply to that message, and ✅ Send takes the buttons away from the message it replies to (`ChangeDigests.thanked` keeps later edits without them). `ChangeDigests` also remembers, for a week and in memory only, which change messages were thanked from, and refuses a second thank-you from one. Phrases are found by their position in `THANK_YOU_PHRASES`, and nothing is stored in the database. | The user wanted to see what is sent before sending it. A reply links the shown thank-you to its change message without storing anything, as callback data has no room for a message ID beside a list ID and a Telegram ID. One thank-you per message keeps a tap from becoming a stream of messages. The bot enforces it, because taps can be repeated or replayed. Keeping it in memory, like the digests, costs a possible second thank-you after a restart, from a message whose buttons are already gone. The service checks both people share the list on every tap, since the IDs can be forged. |
| The admin who approves suggested thank-you phrases is `ALERT_CHAT_ID`, read by the bot as `Settings.admin_telegram_id` and passed to `ThanksService` through `create_dispatcher` and `DatabaseMiddleware`. | That person already runs the server and gets its alerts, so there is no new variable and no change on the server. Without it, suggesting is off. Every decision checks the actor's Telegram ID, since a button's data can be sent by anyone. |
| A thank-you phrase is found by its number: its position in `THANK_YOU_PHRASES`, or 1000 (`APPROVED_PHRASES_FROM`) plus its position among approved phrases, in approval order. | A shown thank-you's ✅ Send carries the number, and must send exactly what was shown. Approvals only add numbers at the end, and a separate range means adding a phrase to the file does not move the approved ones. |
| Services return who to notify (`ListChange.notify`); handlers send the notices. | Services stay free of Telegram, notices go out after the commit, and a user who blocked the bot cannot fail someone else's action. |
| Read models (`ChecklistView`, `ChecklistSummary`) in `application/read_models.py`. | Screens need a list with its items, the actor's role and member names. One object, built by the service, keeps handlers from making several calls, and the overview's counts come from one aggregate query instead of loading every item. |
| The active list (the one plain text adds to) lives in aiogram FSM memory. | It is a UI convenience, not data: losing it on restart costs one tap. Every action still checks membership in the database. See TELEGRAM_INTEGRATION.md §2. |
| Item buttons carry only the item ID; services return the `list_id` to re-render. | Two UUIDs do not fit in 64 bytes of callback data, and deriving the list from the item means a forged list ID cannot be paired with a real item. |
| `UtcDateTime` column type for every timestamp. | SQLite drops UTC offsets. See DATABASE.md §1. |
| `DatabaseSettings` is split from `Settings`. | Alembic needs the database URL but not the bot token. |
| HTML parse mode by default. | Predictable escaping rules. Every piece of user text must be escaped. |
| Enum values equal member names (`"TODO"`, `"OWNER"`). | The stored value is unambiguous whether SQLAlchemy persists enum names or values. |
| Absolute imports only (Ruff `TID252`). | Makes the architecture test simple and imports greppable. |
| Deployed as a systemd service on a Linux VM, from a git checkout with uv; no Docker. See DEPLOYMENT.md. | One bot process (and a short daily job) and one SQLite file: systemd already restarts the bot, starts it at boot, keeps its logs and sandboxes it, so a container would add an image build and a daemon without adding safety. Revisit with a second service (e.g. PostgreSQL) or a container-only host. |
| A configuration error exits with status 78 (`EX_CONFIG`), which the unit does not restart: a missing or malformed setting, or a token Telegram rejects at startup. | Restarting cannot fix those, and would ask Telegram again every few seconds. Other failures (no network at boot, a crash) are restarted. Not covered: a token revoked while the bot runs (aiogram keeps retrying `getUpdates`) and a wrong `DATABASE_URL` (the migration step fails and is retried); both show in the log. |
| Failure alerts: `OnFailure=` runs `deploy/alert.sh` (sh and curl), which messages the admin through the bot's own token; a crash loop once, then every 30 minutes. | The bot must be able to say it is broken when a deploy has broken its Python environment, hence no Python. systemd 255 starts `OnFailure=` units on every failure, including each one followed by a restart (tested on the VM), hence the 30-minute limit. It folds a failure that comes while an alert runs into that run, so the alert checks the state again before it ends. The bot's own token needs no extra setup; the cost is that a token problem cannot be reported, which the admin causes and knows about. |
| CI on GitHub Actions, and deploys from GitHub: the Deploy workflow (a button, or a `v` tag) runs the checks, then creates a GitHub deployment, which a timer on the server picks up and deploys. | The admin asked to deploy by a button or a tag, with checks first. The server pulls, so GitHub holds no SSH key or server address, and SSH stays limited to the admin's IP. A deployment rather than a pushed branch: GitHub refuses to let a workflow's token move a branch or tag across a change to `.github/workflows/`, and each press is a new request, so the same commit can be deployed again. The cost is up to two minutes' delay (90-second checks, within GitHub's 60 requests an hour without a login), and the deploy's log is on the server and in the Telegram message, not on GitHub. For now the checks run only before a deploy, at the admin's request, not on pull requests or pushes: a change that breaks them is found when it is deployed, and the deploy then stops before the server is asked. |
| Deal search's leaflet import is a separate daily job, `checklist-bot deals` (a subcommand of `main.py`) started by `checklist-bot-deals.timer`, not a task inside the bot. | A slow or failing AI request never touches the bot, a failed import reaches the admin through the same `OnFailure=` alert as a failed backup, and `main.py` stays the only composition root. The cost is a second process writing to SQLite. It writes after each Gemini request (four pages) and commits at once, so it never holds the write lock during network calls and the bot waits for it at most milliseconds. Saving per request also means a run stopped by the free tier's daily quota keeps what it read, and the next run reads on: Lidl's food leaflet alone has over a hundred pages. |
| Leaflets come from gazetkowo.pl, one site for all five chains, read through its structured data: the store page's JSON-LD list of leaflets with their dates, and the leaflet page's Next.js payload with its pages in order. Gemini reads the offers off the page images. | The user suggested the site. The chains' own sites would need five scrapers. No PDFs are offered, but Gemini reads images as well, and at 1 280 px wide the prices are legible (spike, 2026-12-15). robots.txt allows everything and the terms say nothing about automated access. Requests go only to two allowed hosts over HTTPS, a second apart, without following redirects, because the URLs come from the pages read. |
| Several Gemini keys in order (`GEMINI_API_KEY=key1,key2`): `GeminiClient` uses the first whose daily quota is not used up, sets one that runs out aside for 30 minutes, and tries the next at once. In memory, per process. | Free-tier quota is per Google project, so keys of several projects add up. The order lets a paid key be the last resort. A rest rather than waiting for Google's next day (midnight Pacific time): a quota refused just before midnight would otherwise bench the new one for a day, and billing turned on or a quota raised counts without a restart. A refused request costs no quota, so the bot and the morning job each find a used-up key with one, which is cheaper than sharing the state. One variable keeps the env file and the deploy and backup units, which keep `GEMINI_API_KEY` from their scripts, as they were. |
| Gemini through its REST API over aiohttp, not Google's `google-genai` SDK. | One endpoint with JSON in and out: aiohttp is already installed (aiogram uses it), so this adds no package. Behind the `OfferExtractor` protocol, so the service is tested with a fake. |
| `gemini-3.5-flash-lite`, low thinking, four pages per request; groceries only. | Measured in the spike: as accurate as `gemini-3.8-flash` on real leaflets, but about 6 seconds a request instead of 108. The user wants groceries only, no tech. A `category` field in the answer's schema keeps electronics, tools and clothes out, and a leaflet whose first three requests find no groceries is abandoned, because Lidl's weekly non-food catalogue alone has 68 pages. |
| Leaflet validity is stored as `DATE` and compared with today's date in Europe/Warsaw (`store_date`), an exception to "timestamps in UTC". | Leaflets print Polish calendar days ("od 14.12 do 16.12"), not instants. Converting them to UTC would shift a day's end by one or two hours. |
| Matching is a search between two Gemini requests (`GeminiItemMatcher`, `DealService._match`). Gemini names Polish search words for each item once ("молоко" → `mleko`), saved with the item (`item_search_words`); our `OfferSearch` finds the offers with words starting like a search word's parts, in a row, at most 60 running today and 30 starting later per item, those found by more specific words first; Gemini then picks, per item, which of its own candidates are that product. Answers are numbers, and a number not given under that item is dropped. | Item names are short, misspelt and in any language, which keyword search alone cannot do, and a search word alone finds too much ("mleko" finds Mlekovita butter and baby formula). Sending every offer did both in one step, but five stores' leaflets are thousands of offers: 2–3 requests of about 25 000 tokens per check, slow and a large share of the free daily quota. Searching first sends a few dozen offers per item, usually in one request, and new items add one small request. Words are word beginnings, so Polish endings match ("kurczak" finds "kurczaka"), and need three letters, as a size alone ("1 l") finds everything; offers are searched in Python because SQLite lowercases only ASCII. Words are kept per item, not shared by title between lists: the prompt naming them holds the list's other item names too, so a crafted item could otherwise steer everyone's words for a common title, and a poor answer would stay for everyone. Numbers keep the answer small and mean a confused answer can only match too little. |
| Matching happens when a list changed since it was last matched: in the morning job after the import, and when someone opens the Deals screen. Not on every new item. Each item keeps its 8 cheapest matches running today and its 8 cheapest starting later. | Gemini is called only when someone looks, or once a day, which keeps a list of fifty items within the free tier and keeps adding items instant. The 🏷 marks on items show the last match until then. "Changed" is computed from timestamps (`DATABASE.md` "When a list is matched again"), so nothing has to remember to mark a list. |
| The bot answers the Deals tap before asking Gemini, and asks with 2 attempts, a 30-second timeout and no retry when Gemini asks for a wait of over 10 seconds, instead of the job's 8 attempts, 5 minutes and waits of up to 2 minutes. Requests share one client, which spaces them, but nobody waits behind another's wait to retry. | Telegram gives up on an unanswered tap after a few seconds. Someone is waiting, so a failure shows the deals found before with a note, instead of retrying for minutes. |
| Each user may have lists matched from the bot 20 times a day (`MatchBudget`, in memory); past that the Deals screen shows the deals found before. The morning job has no limit. | Every match spends the server's free-tier quota, which the morning import needs too, and anyone can start the bot. A count in memory is enough: a restart only grants one more day's allowance. |
| New-deal messages are sent by the daily job's noon run (`deal_notices_due`: a run before noon sends none and leaves its news untold), after matching, with a `Bot` of its own; what is new comes from when each offer was saved (`offers.imported_at`) and up to when each list's members were told about each of its stores (`list_deal_stores.notified_at`), which moves up to the time of the match the news came from, never back, so a list changed since its morning match is still told at noon. | The job is what brings new offers, once a day, so the bot process needs no timer. Timestamps, rather than "offers imported in this run", keep offers that a run saved but could not match (Gemini's quota ran out) for a later run's message instead of losing them, and choosing a store does not announce the offers already there. Per store, so choosing another store does not count the others' untold news as told. |
| The bot serves a health page, `/health` on 127.0.0.1 at `HEALTH_PORT`, that answers 200 while Telegram answers its long polls; an aiogram request middleware (`HeardFromTelegram`) notes each answered `getUpdates`. | Azure's Application Health extension shows the VM as unhealthy unless a page on it answers. "Telegram answered a poll in the last two minutes" also catches what systemd cannot: a bot that runs but cannot reach Telegram, or whose token was revoked. Only on 127.0.0.1, so no port opens. A port that cannot be used is logged and the bot runs without the page. |
| The admin dashboard is a Telegram Mini App, signed in with the init data Telegram signs with the bot's token (`Authorization: tma …` on every request, at most an hour old), for `ALERT_CHAT_ID` only. No cookies, sessions or passwords; opening it in a plain browser is not supported. | It opens on the phone and on a laptop (Telegram Desktop, web.telegram.org) from a button in the bot. Telegram already knows who the admin is, so there is no login to build, leak or brute-force, and no ambient credential another site could make a browser send. The hour limits what a copied header is worth. |
| The bot process serves the dashboard on 127.0.0.1 (`DASHBOARD_PORT`) with aiohttp, already a dependency; Caddy on the VM gives it an https:// address with a free certificate, on a free Azure DNS name. The page is static; `/api/overview` returns JSON. | Telegram opens Mini Apps over HTTPS only. A separate app would need its own memory on a 1 GB VM that has run out of it before; the bot already has the database, the polling health and its own logs. The address is the server's, so it lives in the server's env file, never in the repository. |
| The dashboard shows counts only: no list names, item titles or people's names, and log lines cut short. The one exception is the thank-you phrases waiting for the admin, without who suggested them, which the admin also decides on there (`POST /api/phrases/{id}`, through `ThanksService.decide`). "Active" users come from `users.last_seen_at`, saved at most hourly per user. | Lists are other people's; the admin needs to know how the bot is used, not what is on it. Saving "last seen" on every tap would cost a write per update; an hour is precise enough for "today" and "this week". |
| The deals job saves what each run did in `deal_runs` (kept 30 days), with Gemini's answered requests per API key number; the bot counts its own in memory (`GeminiUsage`). The dashboard adds them up for Google's quota day (midnight Pacific time). | The job is a separate process, and the dashboard is served by the bot: a table is how the job tells it. An API key alone cannot read how much of its quota is used, so the bot counts its own requests. Keys are shown by their place in `GEMINI_API_KEY`, never the key or part of it. The bot's count starts again when it restarts, which the dashboard says. |

## 7. Deviations from the originally proposed structure

- **Project root:** the repository root *is* the `checklist-bot/` directory of the proposal
  (the git repository already existed), so there is no extra nesting level.
- **`config/settings.py`** defines `DatabaseSettings` and `Settings`; see §6.
- **`infrastructure/persistence/models/base.py`** holds the declarative `Base` with a
  constraint naming convention, so Alembic has metadata from day one.
- **`migrations/`** holds `env.py`, `script.py.mako` and `versions/` (the revisions). It is
  not a Python package.
- **`domain/enums/` and `domain/exceptions/`** keep their contents in `__init__.py`. They
  are small; split them into modules when they grow.
- **`docs/SKILLS.md`** was added, as requested.
- **`.claude/skills/`** is not created yet; see SKILLS.md.
