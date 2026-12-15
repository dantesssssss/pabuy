"""deploy/auto-deploy.sh, run as systemd runs it, with fake git, update.sh and curl."""

import json
import os
import subprocess
from pathlib import Path

import pytest

import shell_fakes

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "auto-deploy.sh"
TOKEN = "123456:secret-token"
FIRST, SECOND = "1" * 40, "2" * 40

FAKE_GIT = """#!/bin/sh
# git -C <dir> [-c <setting>]... <command> ...
for arg in "$@"; do
    case "$arg" in
        remote)
            echo "${FAKE_ORIGIN:-https://github.com/someone/checklist-bot.git}"
            exit
            ;;
        fetch)
            if [ -n "${FAKE_FETCH_FAILS:-}" ]; then
                echo "fatal: unable to access 'https://github.com/': Could not resolve host" >&2
                exit 128
            fi
            exit
            ;;
        log)
            for commit in "$@"; do :; done # the last argument
            printf '%s feat(lists): sort items\\n' "$(echo "$commit" | cut -c1-7)"
            exit
            ;;
    esac
done
"""
FAKE_UPDATE = """#!/bin/sh
# Records each deploy: the version asked for, and whether the bot token came along.
printf '%s token=%s\\n' "$1" "${BOT_TOKEN:-none}" >> "$FAKE_DEPLOYS"
exit "${FAKE_DEPLOY_FAILS:-0}"
"""


def deployments(*newest: tuple[int, str]) -> str:
    """GitHub's answer: the newest deployment first, as the API lists them."""
    return json.dumps([{"id": id_, "sha": sha, "task": "deploy:server"} for id_, sha in newest])


class Server:
    """The fakes, a fake /opt/checklist-bot with its update.sh, and the state the script keeps."""

    def __init__(self, root: Path) -> None:
        self.calls, self.deploys = root / "calls", root / "deploys"
        shell_fakes.install(root / "bin", git=FAKE_GIT, curl=shell_fakes.FAKE_CURL)
        shell_fakes.install(root / "app" / "deploy", **{"update.sh": FAKE_UPDATE})
        self.env = {
            "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "BOT_TOKEN": TOKEN,
            "ALERT_CHAT_ID": "123456789",
            "APP_DIR": str(root / "app"),
            "STATE_DIR": str(root / "state"),
            "FAKE_CALLS": str(self.calls),
            "FAKE_DEPLOYS": str(self.deploys),
        }

    def check(self, *newest: tuple[int, str], **env: str) -> subprocess.CompletedProcess[str]:
        """One run of the timer, with GitHub listing the given deployments."""
        return subprocess.run(  # noqa: S603 - our own script, fixed arguments
            ["/bin/sh", str(SCRIPT)],
            env=self.env | {"FAKE_DEPLOYMENTS": deployments(*newest)} | env,
            capture_output=True,
            text=True,
            check=False,
        )

    def deployed(self) -> list[str]:
        return self.deploys.read_text().splitlines() if self.deploys.exists() else []

    def told(self) -> list[str]:
        return [message["text"] for message in shell_fakes.telegram_messages(self.calls)]


@pytest.fixture
def server(tmp_path: Path) -> Server:
    """A server whose first check has run, before anything was deployed from GitHub."""
    server = Server(tmp_path)
    server.check()
    return server


def test_a_requested_deploy_is_deployed_and_announced(server: Server) -> None:
    result = server.check((1, FIRST))

    assert result.returncode == 0, result.stderr
    assert server.deployed() == [f"{FIRST} token=none"]
    [message] = server.told()
    assert message.startswith("✅ Deployed on ")
    assert message.endswith(": 1111111 feat(lists): sort items")


def test_each_request_is_deployed_once(server: Server) -> None:
    server.check((1, FIRST))
    server.check((1, FIRST))  # the next check, nothing new
    server.check((2, SECOND), (1, FIRST))
    server.check((3, FIRST), (2, SECOND))  # rolled back to the first
    server.check((4, FIRST), (3, FIRST))  # Deploy pressed again for the same commit

    assert [line.split()[0] for line in server.deployed()] == [FIRST, SECOND, FIRST, FIRST]
    assert len(server.told()) == 4


def test_an_older_request_never_replaces_a_newer_one(server: Server) -> None:
    server.check((2, SECOND), (1, FIRST))

    server.check((1, FIRST))  # deployment 2 was deleted on GitHub

    assert server.deployed() == [f"{SECOND} token=none"]


def test_the_server_follows_its_repository_even_if_the_name_passes_to_someone_else(
    server: Server,
) -> None:
    server.check((1, FIRST), FAKE_ORIGIN="https://github.com/attacker/checklist-bot.git")

    assert server.deployed() == [f"{FIRST} token=none"]


def test_only_the_deploy_workflows_requests_count(server: Server) -> None:
    """Any job naming an environment makes a deployment, a pull request's from a fork too."""
    server.check((1, FIRST))

    assert server.deployed() == [f"{FIRST} token=none"]


def test_a_new_server_does_not_replace_what_was_deployed_by_hand(tmp_path: Path) -> None:
    server = Server(tmp_path)

    first = server.check((1, FIRST))  # an old release, from before this server existed
    server.check((2, SECOND), (1, FIRST))

    assert first.returncode == 0
    assert server.deployed() == [f"{SECOND} token=none"]


def test_a_failed_deploy_fails_once_and_is_not_retried(server: Server) -> None:
    failed = server.check((1, FIRST), FAKE_DEPLOY_FAILS="1")
    later = server.check((1, FIRST))

    assert failed.returncode != 0  # systemd sends the failure alert
    assert later.returncode == 0
    assert len(server.deployed()) == 1
    assert server.told() == []


@pytest.mark.parametrize(
    "failure", ["FAKE_GITHUB_DOWN", "FAKE_FETCH_FAILS"], ids=["api", "fetch after the api"]
)
def test_github_out_of_reach_is_no_failure_and_a_later_check_deploys(
    server: Server, failure: str
) -> None:
    unreachable = server.check((1, FIRST), **{failure: "yes"})
    back = server.check((1, FIRST))

    assert unreachable.returncode == 0  # no alert at every check while GitHub is down
    assert "trying again at the next check" in unreachable.stderr
    assert back.returncode == 0
    assert len(server.deployed()) == 1


def test_a_deploy_counts_even_if_telegram_cannot_hear_of_it(server: Server) -> None:
    result = server.check((1, FIRST), FAKE_CURL_FAILS="yes")

    assert result.returncode == 0  # a failed deploy alert would be wrong
    assert "chat not found" in result.stderr
    assert len(server.deployed()) == 1


def test_the_token_reaches_curl_only_through_its_input(server: Server) -> None:
    server.check((1, FIRST))

    [message] = shell_fakes.telegram_messages(server.calls)
    assert f'url = "https://api.telegram.org/bot{TOKEN}/sendMessage"' in message["config"]
    assert TOKEN not in message["args"]
