# checklist-bot

A small Telegram bot for personal and shared checklists: to-do lists, shopping lists and
tickable items, shared between people through Telegram invitation links. It is built for two
people first, with room for more users later.

> **Status: early development.** Lists work and can be shared: create to-do and shopping
> lists, add and tick off items, and invite someone with a one-time link. Members are told
> what the others changed, in one message per person and trip. It can run on a Linux server
> as a systemd service. Deal search: a shopping list can watch Lidl, Biedronka, Auchan,
> Rossmann and Hebe: items on offer in their current leaflets get a 🏷 with the price, and
> members get a message when new leaflets bring deals. See
> [Implementation status](#implementation-status).

## Technology stack

| Concern              | Choice                                               |
|----------------------|------------------------------------------------------|
| Language             | Python 3.12+                                         |
| Telegram framework   | [aiogram](https://docs.aiogram.dev/) 3.x (asyncio)   |
| Database             | SQLite through `aiosqlite`                           |
| ORM and migrations   | SQLAlchemy 2.x (async) and Alembic                   |
| Configuration        | pydantic-settings (`.env` plus environment variables) |
| Tests                | pytest with pytest-asyncio                           |
| Lint and format      | Ruff                                                 |
| Type checking        | mypy (strict) with the pydantic plugin               |
| Project management   | [uv](https://docs.astral.sh/uv/)                     |

## Prerequisites

- [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs Python 3.12
  for you if it is missing.
- A Telegram bot token: message [@BotFather](https://t.me/BotFather), send `/newbot` and copy
  the token it gives you.

## Installation

```bash
git clone <repository-url>
cd <repository-directory>
uv sync              # creates .venv and installs runtime and dev dependencies from uv.lock
```

## Environment setup

```bash
cp .env.example .env
```

Then edit `.env`:

| Variable       | Required | Default                                  | Meaning                                    |
|----------------|----------|------------------------------------------|--------------------------------------------|
| `BOT_TOKEN`    | yes      | none                                     | Token from @BotFather. Keep it secret.     |
| `DATABASE_URL` | no       | `sqlite+aiosqlite:///./checklist_bot.db` | SQLAlchemy async URL                       |
| `LOG_LEVEL`    | no       | `INFO`                                   | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `ENVIRONMENT`  | no       | `development`                            | `development` or `production`              |
| `GEMINI_API_KEY` | no     | empty                                    | Gemini API key for deal search, from [AI Studio](https://aistudio.google.com/apikey); the free tier is enough. Empty: deal search is off. Several keys, separated by commas, are used in that order, each until its daily quota is used up; only keys of different Google projects add quota, as one project's keys share it. A Gemini app subscription (also the student plan) does not include API keys. Keep it secret. |
| `GEMINI_MODEL` | no       | `gemini-3.5-flash-lite`                  | Model that reads leaflet pages and matches list items with offers |
| `GEMINI_MIN_INTERVAL_SECONDS` | no | `4`                           | Spacing between Gemini requests, for the free tier's per-minute limit |
| `ALERT_CHAT_ID` | no      | empty                                    | Your Telegram ID: you approve the thank-you phrases users suggest, and on a server the alerts go to you. Empty: nobody can suggest phrases. |
| `HEALTH_PORT`  | no       | empty (8080 on a server)                 | Port of a health page on 127.0.0.1, `/health`: 200 while the bot hears from Telegram, for a server's monitoring (Azure's VM health state). Empty: no health page. |
| `DASHBOARD_PORT` | no     | empty (8081 on a server)                 | Port of the admin dashboard on 127.0.0.1, behind an HTTPS web server. |
| `DASHBOARD_URL` | no      | empty                                    | The dashboard's `https://` address, a site's root such as `https://admin.example.com/`, which that web server gives it (`docs/DEPLOYMENT.md` §3). With both and `ALERT_CHAT_ID`, the admin opens it in Telegram. Empty: no dashboard. |

Environment variables override `.env`. Run commands from the project root, because both
`.env` and the default SQLite path are resolved relative to the current directory.
`.env` is git-ignored: never commit real credentials.

## Running

```bash
uv run alembic upgrade head   # create or upgrade the database; run after every pull
uv run checklist-bot          # start long polling; stop with Ctrl+C
uv run checklist-bot deals    # deal search: import leaflets, match lists, tell members, exit
uv run checklist-bot deals --store hebe   # only one store's (repeat --store for more)
```

`checklist-bot deals` reads the current and upcoming leaflets of the five stores from
[gazetkowo.pl](https://www.gazetkowo.pl), has Gemini read the grocery offers off their
pages, and stores them; leaflets already read are skipped. Then it matches the items of
shopping lists that changed with the offers of the stores they watch, and messages the
members of lists with new deals, through the bot (it needs `BOT_TOKEN` too). On a server a
timer runs it every day at 09:30, and at 12:00, when members hear of the new deals (a run
before noon leaves its messages to the noon run). The first run reads every current leaflet, a few hundred Gemini
requests; if the free tier's daily quota runs out, the next run continues.

In the bot, open a shopping list and tap **🏷 Find deals** to pick stores. The open items'
names are then matched with the offers, when someone opens **🏷 Deals** or in the daily
runs: Gemini names search words for each new item once, the bot finds the offers with
those words, and Gemini picks the right ones among them. Members get a message at noon
when new leaflets bring deals for open items; **🔕 Mute items** under it (or **🔔 Deal
messages** on the Deals screen) turns off messages about single items for the whole list.
Without `GEMINI_API_KEY` the bot shows nothing about deal search.

The bot does not migrate the database itself. Without `alembic upgrade head`, every update
fails with `no such table`. On a server, the systemd service runs the migrations before
every start (see [Deployment](#deployment)).

Only one process may poll a given bot token at a time. A second one gets
`409 Conflict` from Telegram.

## Using the bot

In a private chat with the bot:

- `/newlist`: pick **To-do** or **Shopping**, then send the list's name (or `/cancel`).
- `/lists`: your lists, with done/total counts. Tap one to open it.
- With a list open, send a message to add items, one per line. Tap an item to tick it
  off; **👁 Show done** reveals ticked items, which you can untick or clear.
- **✏️ Edit** removes items one tap at a time, renames the list, and lets the owner delete
  it.
- **👥 Members** shows who is in a list. The owner taps **🔗 Invite someone** and forwards
  the link the bot sends: it works once and expires in 24 hours. Whoever opens it is asked
  to join, and becomes an editor. The owner can remove members; editors can leave.
- When someone changes a shared list, the other members get one message saying what
  changed ("✏️ @anna changed 🛒 Groceries: ☑ ticked off Milk …"). While that person keeps
  going, the same message is updated instead of sending new ones, so a shopping trip makes
  one notification. Each change goes out after 2 seconds, so ticking the wrong item and
  unticking it right away tells no one. Unticking it later takes the tick out of that
  message again, and a message left with nothing to say is deleted.
- A change message that reports a tick has **🙏 Thank you**: it shows a thank-you in a
  random language, exactly as the other person will get it. Send it, roll **🎲 Another
  language**, or **✍️ Write** a message of your own. Add phrases to
  `src/checklist_bot/domain/thank_you_phrases.py`.
- `/settings` → **💛 Suggest a thank-you**: the admin (`ALERT_CHAT_ID`) gets it with
  **✅ Add** and **❌ Reject**, and added phrases join the random pick. The admin's
  `/settings` also lists the suggestions waiting.
- The admin's `/settings` (and menu button) open **📊 Dashboard**, a Telegram Mini App with
  usage totals, deal search runs, Gemini use per key and the bot's health, on the phone or in
  Telegram on a laptop. Counts only, besides the suggested thank-you phrases waiting, which
  the admin can add or reject there too.

Both people must have started the bot. Opening the invitation link takes care of that.

The open list is remembered in memory, so after a restart open it again with `/lists`.

## Deployment

The bot runs on a Linux server as a systemd service, deployed from a git checkout with uv:
no Docker, no open ports. [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) covers the first-time
setup on an Azure VM with Ubuntu 24.04, deploying with the Deploy button on GitHub or a `v`
tag (or `deploy/update.sh` by hand), rolling back, logs, the daily database backups, and the
Telegram alert the bot sends you when it, a backup or a deploy fails. The files it installs
are in `deploy/`; the GitHub workflows are in `.github/workflows/`.

## Development commands

```bash
uv sync                          # install or refresh dependencies
uv run pytest                    # run all tests
uv run pytest tests/unit         # unit tests only
uv run ruff check .              # lint
uv run ruff check --fix .        # lint and apply safe fixes
uv run ruff format .             # format
uv run ruff format --check .     # verify formatting (CI-style)
uv run mypy src/                 # type-check the application (`uv run mypy` also checks tests)
uv run alembic revision --autogenerate -m "describe change"   # new migration
uv run alembic upgrade head      # apply migrations
```

## Implementation status

| Area                                                     | Status          |
|----------------------------------------------------------|-----------------|
| Project layout, tooling (uv, Ruff, mypy, pytest)         | Done            |
| Typed settings (`.env` / environment)                    | Done            |
| Bot and dispatcher factories, entry point, long polling  | Done            |
| Async SQLAlchemy engine and session factory              | Done            |
| Alembic environment (async, SQLite batch mode)           | Done            |
| Domain enums (`ListType`, `MemberRole`), `DomainError`   | Done            |
| Per-update session, service wiring, unit of work         | Done            |
| Users: registration on first contact, profile refresh, `/start` greeting | Done |
| Lists and items (create, add, tick, remove, view, delete) | Done           |
| Sharing: invitations, joining, members, leaving, renaming | Done           |
| Change notices for the other members of a shared list    | Done            |
| A tick undone within 2 seconds is not reported to the others; undone later, it is taken out of the message | Done |
| Thanking whoever ticked items off, in a random language or one's own words | Done |
| Thank-you phrases suggested by users, approved by the admin from `/settings` | Done |
| Editing other members' open list messages in place       | Not planned yet |
| Running on a Linux server: systemd service, deploy script, daily backups | Done |
| Telegram alert to the admin when the bot or a backup fails | Done |
| Docker                                                   | Not planned     |
| CI on GitHub: ruff, mypy and pytest before every deploy (not on pull requests for now) | Done |
| Deploy from GitHub with a button or a `v` tag, after CI passes | Done |
| Deal search: daily import of store leaflets (gazetkowo.pl), grocery offers read by Gemini | Done |
| Deal search: shopping lists watch stores; deals shown on items and a Deals screen | Done |
| Deal search: a message to members, at noon, when new leaflets bring deals for their items | Done |
| Deal search: members mute deal messages about single items | Done |
| Admin dashboard in Telegram: usage totals and the bot's health | Done |
| Admin dashboard: deal search runs and Gemini use per key | Done |
| Admin dashboard: deciding on suggested phrases | Done |

## Documentation

- [docs/PROJECT_SPEC.md](docs/PROJECT_SPEC.md): product requirements, roles and use cases
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): layers, dependency rule and update flow
- [docs/DATABASE.md](docs/DATABASE.md): entities, relationships, constraints and SQLite notes
- [docs/TELEGRAM_INTEGRATION.md](docs/TELEGRAM_INTEGRATION.md): polling, callbacks, deep links, invitations
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): setup, conventions, testing and migrations
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): running the bot on a server, deploys and backups
- [docs/SKILLS.md](docs/SKILLS.md): recommended Claude Code skills and plugins
- [CLAUDE.md](CLAUDE.md): standing instructions for Claude Code sessions
