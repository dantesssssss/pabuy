# Architecture

The application uses a layered architecture inspired by Clean Architecture, sized for a
small bot: four layers, a rule about which way imports may point, and no extra machinery
such as DI containers, command buses or generic base repositories.

## 1. Layers

```text
src/checklist_bot/
├── main.py              composition root: builds everything and starts polling
├── config/              typed settings (pydantic-settings)
├── presentation/        Telegram adapter (aiogram)
│   └── telegram/
│       ├── bot.py           Bot factory
│       ├── dispatcher.py    Dispatcher factory; registers middlewares and routers
│       ├── handlers/        routers: parse input → call service → render
│       │   └── start.py         /start greeting
│       ├── keyboards/       inline keyboard builders, CallbackData factories (none yet)
│       └── middlewares/
│           ├── database.py      session per update; builds services
│           └── user.py          registers the sender; provides current_user
├── application/         use cases
│   ├── interfaces/
│   │   ├── clock.py         Clock type + utc_now
│   │   ├── repositories.py  repository Protocols (UserRepository)
│   │   └── unit_of_work.py  UnitOfWork Protocol (commit)
│   └── services/
│       └── user_service.py  UserService.ensure_registered
├── domain/              business concepts and rules, framework-free
│   ├── entities/            User (implemented); Checklist, ListMember, ListItem, Invitation (planned)
│   ├── enums/               ListType, MemberRole
│   └── exceptions/          DomainError hierarchy
└── infrastructure/      technical implementations
    └── persistence/
        ├── database.py      async engine and session factory
        ├── unit_of_work.py  SqlAlchemyUnitOfWork
        ├── models/          Base, UtcDateTime type, UserModel
        ├── repositories/    SqlAlchemyUserRepository
        └── migrations/      Alembic environment and revisions
```

| Layer | Responsibility | May import | Must not import |
|-------|----------------|------------|-----------------|
| **Domain** | Entities, value types and enums; invariants such as "a completed item records who completed it and when" and "only owners manage members". Raises `DomainError` subclasses. | Standard library | aiogram, SQLAlchemy, Alembic, pydantic-settings, any other project layer |
| **Application** | One service method per use case: loads entities through repository protocols, asks the domain to perform the change, persists it. Defines the protocols it needs in `interfaces/`. | Domain | aiogram, SQLAlchemy, infrastructure, presentation |
| **Infrastructure** | SQLAlchemy models, repositories mapping models ↔ entities, the engine, migrations. | Domain, application (to implement its protocols), config | aiogram, presentation |
| **Presentation** | aiogram routers, filters, keyboards, message text, middlewares. Translates Telegram updates into service calls and results into messages. | Application, domain (enums, exceptions); middlewares and `dispatcher.py` may also import infrastructure for wiring | In `handlers/`: SQLAlchemy, infrastructure |
| **Composition root** (`main.py`) | Loads settings, creates the engine, bot and dispatcher, starts polling, disposes resources. | Everything | n/a |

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
| Invariants of a single entity | Domain entity method | `ListItem.complete(by, at)` sets `completed_by` and `completed_at` together |
| Rules spanning entities or needing data | Application service | "only an OWNER may create an invitation"; "an expired invitation cannot be accepted" |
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
ours, every update: → DatabaseMiddleware (session; user_service, ...)
messages and button taps only:
                   → UserMiddleware (private chats: ensure_registered → current_user)
                   → routers → handler(message, current_user, user_service, ...)
```

`/start` (implemented) is the simplest case: `UserMiddleware` has already registered or
refreshed and committed the user, so the handler only renders the greeting. If sending the
greeting fails, the registration stays saved.

Example of a richer flow: a member taps an item button to mark it completed. This is the
intended flow; it is not implemented yet.

```mermaid
sequenceDiagram
    autonumber
    participant TG as Telegram
    participant DP as aiogram Dispatcher
    participant MW as Middleware
    participant H as Handler (items router)
    participant S as ItemService
    participant D as Domain (ListItem)
    participant R as Repositories (SQLAlchemy)

    TG->>DP: getUpdates returns callback_query (data "item:<id>:done")
    DP->>MW: outer middleware
    MW->>MW: open AsyncSession; build repositories and ItemService
    MW->>H: call handler(callback, callback_data, item_service)
    H->>S: set_completed(actor_telegram_id, item_id, completed=True)
    S->>R: load item, list membership, actor
    S->>S: check that the actor is a member (else raise DomainError)
    S->>D: item.complete(by=actor, at=now)
    S->>R: save item
    S->>S: uow.commit()
    S-->>H: updated list view data
    H->>TG: edit_message_reply_markup (refreshed keyboard)
    H->>TG: answer_callback_query
    MW->>MW: close session (discards anything uncommitted)
```

Notes:

- **Session and transaction:** one `AsyncSession` per update, opened by
  `DatabaseMiddleware` and closed when the update is done. Each service method that changes
  data commits through `UnitOfWork.commit()` once its changes are complete, **before** the
  handler talks to Telegram. A failed reply therefore never undoes saved data, and the SQLite
  write lock is never held during network I/O. Handlers and repositories never commit;
  repositories `flush()` so constraint errors surface at the call site. If a service raises
  before committing, its changes are discarded when the session closes.
- **Errors:** handlers, or one error middleware, catch `DomainError` and show a short
  message (for example as callback-query alert text). Other exceptions are logged and
  produce a generic "something went wrong".
- **Refreshing other members' views** happens after the commit; see
  [TELEGRAM_INTEGRATION.md](TELEGRAM_INTEGRATION.md) §7.

## 5. Dependency injection

The project uses no DI framework. Dependencies are passed in three ways:

1. **Constructors:** `main.py` builds the engine and session factory and hands the factory
   to `create_dispatcher()`, which passes it to `DatabaseMiddleware`. Services receive
   repository protocols, a `UnitOfWork` and a `Clock` through their constructors, so unit
   tests use simple in-memory fakes and a fixed clock.
2. **Middleware data:** `DatabaseMiddleware` puts the per-update services into `data`
   (`user_service`), and `UserMiddleware` adds `current_user`. aiogram passes each value to a
   handler whose signature names it.
3. **Workflow data** (keyword arguments to `Dispatcher(...)`) is available for process-wide
   values but is not used at present.

When a new service is added, `DatabaseMiddleware` constructs it next to `UserService`. If
that list grows long, move the construction into a small `build_services(session)` function;
there is no need for a container.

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
| `UtcDateTime` column type for every timestamp. | SQLite drops UTC offsets. See DATABASE.md §1. |
| `DatabaseSettings` is split from `Settings`. | Alembic needs the database URL but not the bot token. |
| HTML parse mode by default. | Predictable escaping rules. Every piece of user text must be escaped. |
| Enum values equal member names (`"TODO"`, `"OWNER"`). | The stored value is unambiguous whether SQLAlchemy persists enum names or values. |
| Absolute imports only (Ruff `TID252`). | Makes the architecture test simple and imports greppable. |
| No Docker or CI yet. | Not needed to start; recommended as the first infrastructure addition (see DEVELOPMENT.md). |

## 7. Deviations from the originally proposed structure

- **Project root:** the repository root *is* the `checklist-bot/` directory of the proposal
  (the git repository already existed), so there is no extra nesting level.
- **`config/settings.py`** defines `DatabaseSettings` and `Settings`; see §6.
- **`infrastructure/persistence/models/base.py`** holds the declarative `Base` with a
  constraint naming convention, so Alembic has metadata from day one.
- **`migrations/`** holds `env.py`, `script.py.mako` and `versions/` (empty, kept by
  `.gitkeep`). It is not a Python package.
- **`domain/enums/` and `domain/exceptions/`** keep their contents in `__init__.py`. They
  are small; split them into modules when they grow.
- Packages without features yet (`presentation/telegram/keyboards/`) contain only a package
  docstring stating what belongs there. No placeholder classes.
- **`docs/SKILLS.md`** was added, as requested.
- **`.claude/skills/`** is not created yet; see SKILLS.md.
