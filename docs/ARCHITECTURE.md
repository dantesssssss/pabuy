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
│       ├── dispatcher.py    Dispatcher factory; registers routers and middlewares
│       ├── handlers/        routers: parse input → call service → render
│       ├── keyboards/       inline keyboard builders, CallbackData factories
│       └── middlewares/     per-update wiring (DB session → repositories → services)
├── application/         use cases
│   ├── interfaces/          Protocols the use cases depend on (e.g. repositories)
│   └── services/            use-case services
├── domain/              business concepts and rules, framework-free
│   ├── entities/            User, Checklist, ListMember, ListItem, Invitation (planned)
│   ├── enums/               ListType, MemberRole
│   └── exceptions/          DomainError hierarchy
└── infrastructure/      technical implementations
    └── persistence/
        ├── database.py      async engine and session factory
        ├── models/          SQLAlchemy ORM models (Base so far)
        ├── repositories/    implementations of application.interfaces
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

Example: a member taps an item button to mark it completed. This is the intended flow; it
is not implemented yet.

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
    S-->>H: updated list view data
    H->>TG: edit_message_reply_markup (refreshed keyboard)
    H->>TG: answer_callback_query
    MW->>MW: commit on success / roll back on exception
```

Notes:

- **Session and transaction:** one `AsyncSession` per update, opened by a middleware from
  the `session_factory` workflow data. It commits after the handler returns and rolls back
  on exceptions. Services never commit. See §6 for the alternative.
- **Errors:** handlers, or one error middleware, catch `DomainError` and show a short
  message (for example as callback-query alert text). Other exceptions are logged and
  produce a generic "something went wrong".
- **Refreshing other members' views** happens after the commit; see
  [TELEGRAM_INTEGRATION.md](TELEGRAM_INTEGRATION.md) §7.

## 5. Dependency injection

The project uses no DI framework. It relies on two mechanisms:

1. **aiogram workflow data:** keyword arguments given to `Dispatcher(...)` (today:
   `session_factory`) are injected by parameter name into middlewares and handlers.
2. **Middleware data:** a middleware puts per-update objects (session, services) into
   `data`, and aiogram passes them to handlers by parameter name.

Services receive repository protocols through their constructors, so unit tests pass in
simple in-memory fakes.

## 6. Design decisions

| Decision | Rationale |
|----------|-----------|
| Domain entities are plain dataclasses, separate from ORM models; repositories map between them. | Keeps the domain free of SQLAlchemy, as required. The cost is some mapping code, acceptable for five entities. SQLAlchemy imperative mapping of dataclasses would avoid the duplication but has subtler behaviour. |
| Repository protocols are added with their entities, not ahead of them. | No speculative interfaces. |
| Session per update in a middleware, with commit there. | Simple, and one update is one unit of work. Alternative: a small UnitOfWork protocol in `application/interfaces` if services need explicit transaction control (for example to notify members only after a commit). Revisit when the first multi-step use case lands. |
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
- **`domain/entities/`, `application/interfaces/`, `application/services/`,
  `presentation/telegram/{handlers,keyboards,middlewares}/`,
  `infrastructure/persistence/repositories/`** contain only a package docstring stating
  what belongs there. No placeholder classes.
- **`docs/SKILLS.md`** was added, as requested.
- **`.claude/skills/`** is not created yet; see SKILLS.md.
