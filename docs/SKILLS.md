# Claude Code skills, plugins and MCP servers

Recommended Claude Code extensions for working on this repository, and how to get them.
None of them is required to build, run or test the bot.

## 1. What is (and is not) a dependency

| Kind | Example | Declared in | Affects the bot at runtime? |
|------|---------|-------------|-----------------------------|
| Project dependency | `aiogram`, `pytest` | `pyproject.toml` + `uv.lock` | Yes (runtime group) / dev only |
| Claude Code skill | `/code-review`, a repo skill in `.claude/skills/` | Bundled with Claude Code, installed via a plugin, or committed under `.claude/skills/` | No |
| Claude Code plugin | `pyright-lsp@claude-plugins-official` | The user's Claude Code settings | No |
| MCP server | a server exposing tools to Claude | Claude Code MCP configuration (`.mcp.json` or user settings) | No |

Skills, plugins and MCP servers change how Claude Code works on the code. They are never
added to `pyproject.toml`.

## 2. How these recommendations were checked

Verified on 2026-12-14 against:

- The skills bundled with the installed Claude Code (the session's available skill list).
- The locally cloned official marketplace `claude-plugins-official`
  (`github.com/anthropics/claude-plugins-official`, licensed Apache-2.0; each recommended
  plugin directory carries its own Apache-2.0 `LICENSE` and is authored by Anthropic).
  For each plugin, its manifest and README were read.

Nothing below has been installed or copied into this repository.

## 3. Recommended

### Built-in skills (bundled with Claude Code, no installation)

| Skill | Responsible for | When Claude should use it | Status |
|-------|-----------------|---------------------------|--------|
| `/code-review` | Reviews the current diff (or a PR or branch) for correctness bugs and CLAUDE.md violations. `--fix` applies fixes. | Before reporting any non-trivial change as done; before opening a PR. | **Essential** |
| `/security-review` | Security review of the pending changes on the branch. | Any change touching invitations and tokens, permissions and membership, callback handling, deep-link parsing, configuration or secrets. | **Essential** for those areas |
| `/simplify` | Quality cleanup of changed code (reuse, simplification, efficiency); does not hunt bugs. | After a feature works, before `/code-review`. | Optional |

Use them by typing the slash command, or by asking Claude to run the review. Their exact
names and flags depend on the Claude Code version; `/help` lists what is available.

### Plugins from the official marketplace

The `claude-plugins-official` marketplace is available in Claude Code by default.

| Plugin | Responsible for | When it is used | Status | Install |
|--------|-----------------|-----------------|--------|---------|
| `pyright-lsp` | Connects the Pyright language server, so Claude gets live type diagnostics and code navigation for `.py` files. | Automatically while Claude edits Python. | Optional, recommended | `/plugin install pyright-lsp@claude-plugins-official` |
| `pr-review-toolkit` | Six review agents: code-reviewer, pr-test-analyzer, silent-failure-hunter, type-design-analyzer, comment-analyzer, code-simplifier. | Before merging a larger feature, e.g. `/pr-review-toolkit:review-pr`. The silent-failure-hunter suits Telegram error handling (swallowed `TelegramBadRequest` and similar). | Optional | `/plugin install pr-review-toolkit@claude-plugins-official` |
| `security-guidance` | Regex warnings on edits, an LLM review of the diff at the end of each turn, and an agentic review plus local secret scan on `git commit`. | Continuously, through hooks. | Optional. It adds latency and model usage on every turn, and installs the Agent SDK (hundreds of MB) on first use. `/security-review` covers the essentials on demand. | `/plugin install security-guidance@claude-plugins-official` |
| `feature-dev` | A guided 7-phase feature workflow (explore, clarify, design, implement, review). | Starting a larger feature, e.g. invitations, as `/feature-dev <description>`. | Optional | `/plugin install feature-dev@claude-plugins-official` |

Notes:

- `pyright-lsp` needs the `pyright` language server on `PATH`, per its README:
  `npm install -g pyright` or `pipx install pyright`. It is a developer tool, not a project
  dependency. **mypy remains the type checker of record**; where Pyright and mypy disagree,
  mypy wins.
- To enable a plugin for everyone working in this repository, add it to a committed
  `.claude/settings.json` (`"enabledPlugins": {"pyright-lsp@claude-plugins-official": true}`).
  This repository does not do that yet; plugin choice is left to each developer.

## 4. Considered and not recommended

| Candidate | Why not |
|-----------|---------|
| `telegram@claude-plugins-official` | It is **not** a bot-development skill. It is a messaging bridge that lets you chat with a Claude Code session through a Telegram bot. Never give it this project's bot token: two processes long-polling one token conflict (HTTP 409). |
| `code-review@claude-plugins-official` | Duplicates the built-in `/code-review`, and the two would collide on the command name. |
| Third-party marketplace entries (e.g. `superpowers`, `mattpocock-skills`) | Listed in the marketplace but published by third parties. Their content and licenses have not been reviewed for this project. Do not install them without that review. |
| Telegram / aiogram skill | **None found** in the bundled skills or the official marketplace. `docs/TELEGRAM_INTEGRATION.md` serves as the project's guidance. |
| Clean Architecture skill | **None found.** `docs/ARCHITECTURE.md` and `tests/unit/test_architecture.py` serve instead. |
| Python testing (pytest) skill | **None found** that is specific to pytest. `docs/DEVELOPMENT.md` §4 defines the strategy. |

## 5. MCP servers

None are needed. The bot's own database is a local SQLite file that Claude can inspect with
`sqlite3` through the shell when necessary. Revisit only if a real need appears.

## 6. Repository-level skills

Repository skills live in `.claude/skills/<skill-name>/SKILL.md`, are committed, and are
loaded by Claude Code for everyone working in the repository. **None exist yet**, on
purpose: a skill should capture a workflow that has actually been done a few times, not
one that is imagined.

Candidates once the first features exist:

| Candidate | Would cover |
|-----------|-------------|
| `add-migration` | Change models → autogenerate → review checklist for SQLite batch operations → upgrade/downgrade test → `alembic check`. |
| `add-bot-feature` | Adding a feature across layers in the documented order: domain entity/rule → service + protocol → repository + model + migration → router + keyboard → tests → docs. |

Create them with Claude Code's skill-authoring support (the `skill-creator` skill, where
available) or by hand, keep each `SKILL.md` short, and reference the `docs/` files instead
of copying them.
