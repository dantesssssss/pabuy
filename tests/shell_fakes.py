"""Fake server commands for testing the shell scripts in deploy/ as systemd runs them.

Each test puts the fakes first on PATH. The fake curl records what would go to Telegram and
answers GitHub's API for the repository someone/checklist-bot, ID 4242, which lists the
deployments in $FAKE_DEPLOYMENTS. Any other repository or question gets an answer that a test
must never act on.
"""

import itertools
from pathlib import Path

FAKE_CURL = """#!/bin/sh
case "$*" in
    *https://api.github.com/*)
        if [ -n "${FAKE_GITHUB_DOWN:-}" ]; then
            echo "curl: (6) Could not resolve host: api.github.com" >&2
            exit 6
        fi
        case "$*" in
            *"/repos/someone/checklist-bot") echo '{"id": 4242}' ;;
            *"/repositories/4242/deployments?task=deploy:server&environment=production&per_page=1")
                printf '%s' "$FAKE_DEPLOYMENTS" ;;
            *"/repos/"*) echo '{"id": 666}' ;;
            *) echo '[{"id": 666, "sha": "6666666666666666666666666666666666666666"}]' ;;
        esac
        exit 0
        ;;
esac
# Telegram. Records one call in its own numbered directory: the arguments, NUL-separated, the config
# from stdin, and the message file, copied because the scripts delete it.
mkdir -p "$FAKE_CALLS"
call="$FAKE_CALLS/$(ls "$FAKE_CALLS" | wc -l | tr -d ' ')"
mkdir "$call"
for arg in "$@"; do
    printf '%s\\0' "$arg"
    case "$arg" in text@*) cp "${arg#text@}" "$call/text" ;; esac
done > "$call/args"
cat > "$call/config"
# What happens elsewhere while the message is being sent.
if [ -n "${FAKE_WHILE_SENDING:-}" ]; then sh -c "$FAKE_WHILE_SENDING"; fi
if [ -n "${FAKE_CURL_FAILS:-}" ]; then
    printf '{"ok":false,"description":"Bad Request: chat not found"}'
    exit 22
fi
printf '{"ok":true}'
"""


def install(bin_dir: Path, **commands: str) -> None:
    """Writes each command's script into bin_dir, executable."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, body in commands.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)


def telegram_messages(calls: Path) -> list[dict[str, str]]:
    """Each call of the fake curl: its config (from stdin), its arguments, and the form fields."""
    if not calls.exists():
        return []
    messages = []
    for call in sorted(calls.iterdir(), key=lambda path: int(path.name)):
        args = (call / "args").read_text().split("\0")[:-1]
        fields = dict(
            _field(call, arg)
            for previous, arg in itertools.pairwise(args)
            if previous == "--data-urlencode"
        )
        messages.append(fields | {"config": (call / "config").read_text(), "args": "\n".join(args)})
    return messages


def _field(call: Path, arg: str) -> tuple[str, str]:
    """A form field as curl sends it, from `name=value` or `name@file` (copied by the fake)."""
    if arg.startswith("text@"):
        return "text", (call / "text").read_text()
    name, value = arg.split("=", 1)  # raw: curl encodes it
    return name, value
