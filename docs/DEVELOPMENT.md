# Development guide

## 1. Local setup

```bash
uv sync                 # .venv with runtime and dev dependencies, pinned by uv.lock
cp .env.example .env    # then set BOT_TOKEN (use a separate development bot)
uv run alembic upgrade head
uv run checklist-bot
```

- Python comes from `.python-version` (3.12). uv downloads it if it is missing. The code
  targets 3.12+ (`requires-python = ">=3.12"`).
- Run everything from the project root: `.env` and the default SQLite path are relative
  to the working directory.
- IDE: point the interpreter at `.venv/bin/python`.

## 2. Dependency management

There are three kinds of "dependencies"; only the first lives in this repository's
package metadata:

| Kind | Where it is declared | Managed with |
|------|----------------------|--------------|
| Python packages the bot needs at runtime | `pyproject.toml` `[project].dependencies` + `uv.lock` | `uv add <pkg>` |
| Development tools (pytest, Ruff, mypy) | `pyproject.toml` `[dependency-groups].dev` + `uv.lock` | `uv add --dev <pkg>` |
| Claude Code skills, plugins and MCP servers | Claude Code configuration, not `pyproject.toml` | See [SKILLS.md](SKILLS.md) |

Rules:

- Never edit `uv.lock` by hand. Commit it together with `pyproject.toml`.
- Runtime dependencies carry an upper bound on the next major version
  (`aiogram>=3.34,<4`), so a major upgrade is a deliberate change.
- Upgrade one package with `uv lock --upgrade-package <pkg>`, or everything with
  `uv lock --upgrade`, then run the full check suite.
- Propose new dependencies before adding them (see CLAUDE.md). Current runtime dependencies
  and why each is needed:

| Package | Why |
|---------|-----|
| `aiogram` | Telegram Bot API framework |
| `sqlalchemy[asyncio]` | ORM. The `asyncio` extra installs `greenlet`, which SQLAlchemy 2.1 requires for `AsyncEngine`. |
| `aiosqlite` | Async SQLite driver used by `sqlite+aiosqlite://` URLs |
| `alembic` | Schema migrations |
| `pydantic`, `pydantic-settings` | Typed configuration (`pydantic` is also imported directly, for `SecretStr`) |

## 3. Coding conventions

- **Style:** Ruff formatter, line length 100. Ruff lint rules are in `pyproject.toml`; they
  include import sorting, pyupgrade, bugbear, bandit (security), async pitfalls, pytest
  style, and a ban on relative imports.
- **Typing:** full annotations, `mypy --strict` with the pydantic plugin. Use `X | None`,
  built-in generics, `type` aliases and `typing.Protocol` for ports. Avoid `Any`; if one is
  unavoidable, keep it at the edge (for example aiogram's `data: dict[str, Any]` in
  middlewares).
- **Async:** `async def` for anything doing I/O. No blocking calls (`time.sleep`, sync file
  or network I/O) inside coroutines.
- **Naming:** modules and functions `snake_case`; classes `PascalCase`; ORM models end in
  `Model` (`ChecklistModel`) to keep them apart from domain entities (`Checklist`).
  Repository implementations are prefixed `SqlAlchemy` (`SqlAlchemyUserRepository`).
- **Routers:** each handler module exposes `create_router() -> Router` and registers its
  handlers inside it. No module-level routers (see ARCHITECTURE.md §6).
- **Timestamps:** every datetime column uses `UtcDateTime`; passing a naive datetime raises.
- **Domain objects:** `@dataclass(slots=True)`, with methods that enforce invariants. No
  framework imports.
- **Errors:** raise `DomainError` subclasses for rule violations. Do not catch broad
  exceptions except at the presentation edge, where they are logged.
- **Time:** obtain "now" in the service layer (`datetime.now(UTC)`) and pass it to domain
  methods, so tests stay deterministic.
- **Docs:** update the matching `docs/*.md` in the same change as the behaviour.

## 4. Testing strategy

```text
tests/
├── unit/          fast, no I/O: domain rules, services with fake repositories, config
└── integration/   real temporary SQLite database, Alembic
```

| What | How |
|------|-----|
| Domain entities | Plain unit tests of invariants (completion, roles, invitation validity). |
| Application services | Unit tests with small in-memory fakes implementing the repository protocols. No mocks of SQLAlchemy. |
| Repositories | Integration tests against a temporary SQLite file. The `session_factory` fixture in `tests/integration/conftest.py` provides a fresh database with the current schema. |
| Services | Also assert commits: use a fake `UnitOfWork` that counts `commit()` calls, so a missing commit (data silently discarded) or a needless one (a write lock on every update) is caught. |
| Middlewares | Call the middleware directly with a stub handler (`test_user_middleware.py`). Behaviour that depends on the real dispatcher (middleware order, which update types are covered, commit before reply) is covered by the end-to-end flow tests. |
| Handlers | Keep them thin enough that service tests cover the logic. Test rendering through pure functions (`welcome_text`). For each user-facing flow, add one end-to-end test that feeds an `Update` into the real `create_dispatcher()` with a `RecordingSession` in place of Telegram (`tests/integration/test_start_flow.py`). Do not spin up a fake Telegram server. |
| Architecture | `tests/unit/test_architecture.py` enforces the layer import rules. |
| Schema drift | `tests/integration/test_migrations.py` upgrades an empty database to head and runs `alembic check`. |

Conventions:

- `pytest-asyncio` runs in auto mode: write `async def test_...` with no decorator.
- Tests never read the developer's `.env`. Settings tests pass `_env_file=None` and clear the
  relevant environment variables.
- No network access in tests. Telegram is never called.
- Do not add tests that only assert that something exists, or that duplicate type checking.

## 5. Linting, formatting and type checking

```bash
uv run ruff check .            # lint
uv run ruff check --fix .      # lint and apply safe fixes
uv run ruff format .           # format in place
uv run ruff format --check .   # verify formatting only
uv run mypy src/               # type-check application code
uv run mypy                    # type-check src and tests (paths from pyproject.toml)
uv run pytest                  # tests
```

Full pre-commit check:

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

Generated Alembic revisions are excluded from mypy. Ruff still lints and formats them; the
Alembic post-write hooks do that automatically.

## 6. Migrations

Alembic lives at `src/checklist_bot/infrastructure/persistence/migrations`, configured by
`alembic.ini` at the project root. The database URL comes from `DATABASE_URL` (no bot token
needed).

```bash
# after changing or adding ORM models (import new model modules in models/__init__.py!)
uv run alembic revision --autogenerate -m "create lists and items"
#   → review the generated file in migrations/versions/ (autogenerate is not always right)
uv run alembic upgrade head          # apply
uv run alembic downgrade -1          # roll back one revision
uv run alembic history               # list revisions
uv run alembic upgrade head --sql    # print SQL without executing (offline mode)
uv run alembic check                 # fail if models and migrations differ
```

- Revision files are named `YYYY_MM_DD_HHMM-<rev>_<slug>.py` and are fixed up with
  `ruff check --fix` and `ruff format` automatically after generation.
- SQLite runs in **batch mode**: column and constraint changes rebuild the table. Review
  such migrations carefully. Migrations run without `PRAGMA foreign_keys=ON` on purpose
  (see DATABASE.md §5).
- One logical change per revision. Never edit a revision that has been applied anywhere
  outside your machine; add a new one instead.
- Check that `downgrade()` actually works for each new revision.

## 7. Commits

This project uses [Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/).
Commits before `feat(users): add user registration and /start` predate the convention.

### Format

```text
<type>(<scope>): <description>

[optional body: what changed and why]

[optional footer(s), e.g. BREAKING CHANGE: ...]
```

- **Description:** imperative mood ("add", not "added" or "adds"), lowercase first word,
  no trailing period. Keep the header line within 72 characters.
- **Body:** explain *why*, and any decision a reader could not infer from the diff. Wrap at
  72 characters. Optional for small changes.
- **One logical change per commit.** A model change and its Alembic migration belong in the
  same commit; documentation for a change goes in the commit that makes the change.

### Types

| Type | Use for | Example |
|------|---------|---------|
| `feat` | New user-visible behaviour | `feat(lists): add shopping list creation` |
| `fix` | A bug fix | `fix(users): keep registration when the reply fails` |
| `refactor` | Code change with no behaviour change | `refactor(bot): build routers per dispatcher` |
| `perf` | Performance improvement | `perf(db): index list_items by list and state` |
| `test` | Adding or correcting tests only | `test(items): cover concurrent completion` |
| `docs` | Documentation only | `docs: describe the invitation flow` |
| `build` | Dependencies, `pyproject.toml`, `uv.lock`, packaging | `build(deps): bump aiogram to 3.35` |
| `ci` | CI configuration | `ci: run ruff, mypy and pytest on push` |
| `chore` | Maintenance that fits none of the above (tooling config, `.gitignore`) | `chore: ignore local SQLite files` |

No other types are used.

### Scopes

Optional, but preferred when a change sits in one area. Use a **feature** scope for
behaviour and a **technical** scope for cross-cutting work:

| Scope | Area |
|-------|------|
| `users`, `lists`, `items`, `invitations` | A product feature, across all layers |
| `bot` | Telegram wiring: dispatcher, middlewares, shared keyboards |
| `db` | Engine, ORM base, column types, migration environment |
| `config` | Settings and `.env` handling |
| `deps` | Dependency changes (with `build`) |

Add a new scope only for a new feature area, and list it here when you do.

### Breaking changes

Mark a commit `!` (e.g. `feat(config)!: require ADMIN_ID`) and add a `BREAKING CHANGE:`
footer when deploying it needs manual action:

- a new required environment variable or a renamed one;
- a migration that cannot be downgraded or that deletes data;
- a change that invalidates existing callback buttons or invitation links in chats.

## 8. Troubleshooting

| Symptom | Cause |
|---------|-------|
| `ValidationError: bot_token Field required` | No `BOT_TOKEN` in `.env` or the environment, or the command was not run from the project root. |
| `Telegram rejected BOT_TOKEN` | The token is wrong or was revoked in @BotFather. |
| `TelegramConflictError` / 409 | Another process is polling the same token. |
| `no such table: users` on every update | The database was not migrated. Run `uv run alembic upgrade head`. |
| `ImportError: ... requires that the Python 'greenlet' library is installed` | SQLAlchemy was installed without the `asyncio` extra. Run `uv sync`. |

## 9. Claude Code skills

Full details, sources and install commands are in [SKILLS.md](SKILLS.md). Summary:

| Skill / plugin | Responsible for | When Claude should use it | Essential? | How to get it |
|----------------|-----------------|---------------------------|------------|---------------|
| `/code-review` (built-in) | Reviewing the current diff for correctness bugs | Before reporting any non-trivial change as done | **Essential** | Bundled with Claude Code |
| `/security-review` (built-in) | Security review of pending changes | Changes to invitations, permissions, membership, callback handling, configuration | **Essential** for those areas | Bundled with Claude Code |
| `/simplify` (built-in) | Cleanup of changed code (reuse, simplification) | After a feature works, before review | Optional | Bundled with Claude Code |
| `pyright-lsp` plugin | Python language server: live diagnostics and navigation for Claude | Continuously while editing Python | Optional (recommended) | `/plugin install pyright-lsp@claude-plugins-official`, plus a `pyright` binary |
| `pr-review-toolkit` plugin | Specialised review agents (tests, silent failures, type design) | Before merging larger features | Optional | `/plugin install pr-review-toolkit@claude-plugins-official` |
| `security-guidance` plugin | Edit-time security warnings plus an LLM diff review at the end of each turn | If you want continuous security checks (adds latency and model cost) | Optional | `/plugin install security-guidance@claude-plugins-official` |

No verified skill was found for aiogram/Telegram bot development, Clean Architecture or
pytest specifically. This repository's docs and `CLAUDE.md` cover those instead.
