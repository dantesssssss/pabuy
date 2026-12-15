# CLAUDE.md

Standing instructions for Claude Code in this repository.

## Before changing anything

- Read `README.md` first, then the documents in `docs/` that cover the area you are touching:
  - Layers and where code goes: `docs/ARCHITECTURE.md`
  - Schema, constraints and migrations: `docs/DATABASE.md`
  - Handlers, callbacks, deep links and message editing: `docs/TELEGRAM_INTEGRATION.md`
  - Product behaviour and permissions: `docs/PROJECT_SPEC.md`
  - Commands, conventions and the testing strategy: `docs/DEVELOPMENT.md`
  - Running on a server, deploys and backups: `docs/DEPLOYMENT.md`, `deploy/` and
    `.github/workflows/`
- When code and docs disagree, say so. Do not silently follow either one.

## Architecture rules

- Follow the layering in `docs/ARCHITECTURE.md`: presentation → application → domain;
  infrastructure implements `application/interfaces`. `main.py` is the only composition root.
- Domain code (`src/checklist_bot/domain`) must not import aiogram, SQLAlchemy, Alembic,
  pydantic-settings or any other project layer. Application code must not import aiogram,
  SQLAlchemy or infrastructure. `tests/unit/test_architecture.py` enforces this; fix the
  design, never the test, when it fails.
- Business rules (permissions, completion, invitation validity) live in domain entities and
  application services. Handlers only parse input, call a service and render the result.
- Pass dependencies through constructors, aiogram middleware data and, for state that lives
  as long as the dispatcher (`ChangeDigests`), dispatcher workflow data set in
  `create_dispatcher()`. New services are constructed in `DatabaseMiddleware`. Do not add a
  DI container, global state or module-level singletons beyond `get_settings()`.
- Handler modules expose `create_router()`; never define a module-level router.
- Services that change data call `UnitOfWork.commit()` once their changes are complete,
  before returning. Handlers and repositories never commit, and Telegram calls never happen
  inside an open write transaction.
- Handlers needing the acting user take a `current_user: User` parameter (set by
  `UserMiddleware`); never look users up by Telegram ID in a handler.
- Handlers let `DomainError` propagate: the `errors` router shows its message to the user.
  Write `DomainError` messages for users, never with internal details.
- Router order in `create_dispatcher()` matters: `items` takes any plain text and stays
  last; `invitations` goes before `start`, which would also match `/start <token>`.
- Avoid unnecessary abstractions: no interface without a second implementation or a test
  that needs it, no base classes for one subclass, no empty placeholder modules.

## Code conventions

- Python 3.12+. Type hints everywhere; `mypy --strict` must pass.
- Use `async def` for anything that does I/O (Telegram, database, files). Never call blocking
  I/O inside a coroutine.
- Absolute imports only (`from checklist_bot.domain...`); Ruff enforces this.
- UUIDs for application identifiers; `int` (BIGINT in the database) for Telegram user and chat IDs.
- Store and compare timestamps in UTC.
- Messages use HTML parse mode: escape all user-provided text before sending it.
- Treat callback data and deep-link payloads as untrusted input. Check membership and role on
  every action.

## Tests

- Write meaningful tests for business logic: domain rules and service behaviour, with fakes
  for repository protocols. Test repositories against a real temporary SQLite database.
- No tests that only assert a class exists or that re-check what mypy already checks.
- Every schema change needs an Alembic migration; `tests/integration/test_migrations.py`
  fails when models and migrations drift apart.

## Security

- Never put credentials in source code, tests, docs or commits. Configuration comes from
  `.env` or the environment; `.env` is git-ignored and `.env.example` holds placeholders only.
- Never log `BOT_TOKEN` or invitation tokens.

## Change discipline

- Prefer small, focused changes, one concern per change.
- Do not add dependencies silently. Propose the package and the reason first, then add it
  with `uv add` (or `uv add --dev`) so `pyproject.toml` and `uv.lock` stay in sync.
- Update the documentation in the same change when architecture, schema, configuration or
  behaviour changes. Update `README.md`'s implementation status when a feature lands.
- Before reporting work as done, run:
  ```bash
  uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
  ```

## Commits

- Use Conventional Commits with only the types and scopes listed in `docs/DEVELOPMENT.md` §7:
  `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `build`, `ci`, `chore`.
  Example: `feat(lists): add shopping list creation`.
- Imperative, lowercase description, no trailing period, header within 72 characters.
  The body explains why.
- When suggesting or writing a commit message, follow this format. Commit only when asked.

## Claude Code skills

See `docs/SKILLS.md` for what is recommended and why.

- Run `/code-review` on non-trivial changes before reporting them as done.
- Run `/security-review` on changes that touch invitations, permissions, membership, callback
  handling or configuration.
- `/simplify` is optional, for cleaning up a change once it works.
- If the `pyright-lsp` plugin is enabled, its diagnostics are advisory. mypy is the project's
  type checker of record.
- Repository-level skills, when added, live in `.claude/skills/<skill-name>/SKILL.md`. Read the
  relevant `SKILL.md` before doing the task it covers. Do not install third-party skills or
  plugins without the user's approval and a check of their source and license.
