"""deploy/alert.sh, run as systemd runs it, with fake systemctl, journalctl and curl on PATH."""

import os
import subprocess
from pathlib import Path

import pytest

import shell_fakes

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "alert.sh"
TOKEN = "123456:secret-token"
CHAT_ID = "123456789"
UNIT = "checklist-bot.service"
LOG = "Invalid configuration: BOT_TOKEN: Field required"

FAKE_SYSTEMCTL = """#!/bin/sh
# systemctl show <unit> --property=<name> --value: the value the test put in $FAKE_UNIT/<name>.
for arg in "$@"; do
    case "$arg" in --property=*) cat "$FAKE_UNIT/${arg#--property=}" ;; esac
done
"""
FAKE_JOURNALCTL = """#!/bin/sh
# journalctl --unit=<unit> --lines=<n> ...: the last n lines, as the real one prints them.
lines=10
for arg in "$@"; do
    case "$arg" in --lines=*) lines=${arg#--lines=} ;; esac
done
printf '%s\\n' "$FAKE_LOG" | tail -n "$lines"
"""


class Server:
    """A temporary bin directory with the fakes, the failed unit's state, and the alert's."""

    def __init__(self, root: Path) -> None:
        self.bin, self.unit, self.calls = root / "bin", root / "unit", root / "calls"
        self.state = root / "state"
        self.unit.mkdir()
        shell_fakes.install(
            self.bin,
            systemctl=FAKE_SYSTEMCTL,
            journalctl=FAKE_JOURNALCTL,
            curl=shell_fakes.FAKE_CURL,
        )
        self.env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "BOT_TOKEN": TOKEN,
            "ALERT_CHAT_ID": CHAT_ID,
            "STATE_DIR": str(self.state),
            "FAKE_UNIT": str(self.unit),
            "FAKE_CALLS": str(self.calls),
            "FAKE_LOG": LOG,
        }
        self.stopped()

    def stopped(self, code: int = 1, status: int = 78, result: str = "exit-code") -> None:
        """The unit failed and systemd does not restart it."""
        self._set(ActiveState="failed", ExecMainCode=code, ExecMainStatus=status, Result=result)

    def crashing(self) -> None:
        """The unit failed and systemd restarts it."""
        self._set(ActiveState="activating", ExecMainCode=1, ExecMainStatus=1, Result="exit-code")

    def _set(self, **properties: object) -> None:
        for name, value in properties.items():
            (self.unit / name).write_text(f"{value}\n")

    def alert(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - our own script, fixed arguments
            ["/bin/sh", str(SCRIPT), UNIT],
            env=self.env | env,
            capture_output=True,
            text=True,
            check=False,
        )

    def wait(self, minutes: int) -> None:
        """Lets time pass for what the alert keeps in STATE_DIR."""
        for path in self.state.iterdir():
            then = path.stat().st_mtime - minutes * 60
            os.utime(path, (then, then))

    def sent(self) -> list[dict[str, str]]:
        return shell_fakes.telegram_messages(self.calls)


@pytest.fixture
def server(tmp_path: Path) -> Server:
    return Server(tmp_path)


def test_a_bot_that_stopped_for_good_is_reported_with_its_log(server: Server) -> None:
    result = server.alert()

    assert result.returncode == 0, result.stderr
    [message] = server.sent()
    assert message["chat_id"] == CHAT_ID
    assert message["text"].startswith(f"🚨 {UNIT} on ")
    assert "exited with status 78 and was not restarted. It needs you." in message["text"]
    assert LOG in message["text"]


@pytest.mark.parametrize(
    ("code", "status", "result", "expected"),
    [
        (1, 1, "exit-code", "exited with status 1"),
        (2, 9, "signal", "was killed by signal KILL"),
        (0, 0, "exit-code", "failed before it started (exit-code)"),
    ],
    ids=["exited", "killed", "migration failed"],
)
def test_the_alert_says_how_the_unit_failed(
    server: Server, code: int, status: int, result: str, expected: str
) -> None:
    server.stopped(code, status, result)

    server.alert()

    [message] = server.sent()
    assert f"{UNIT} on " in message["text"]
    assert f" {expected} and was not restarted" in message["text"]


def test_the_token_and_the_log_stay_off_the_command_line(server: Server) -> None:
    server.alert()

    [message] = server.sent()
    assert f'url = "https://api.telegram.org/bot{TOKEN}/sendMessage"' in message["config"]
    assert TOKEN not in message["args"]
    assert LOG not in message["args"]


def test_a_crash_loop_is_reported_once_per_half_hour(server: Server) -> None:
    server.crashing()

    server.alert()
    for _ in range(5):  # still crashing 4, 8, ... 20 minutes later
        server.wait(minutes=4)
        server.alert()

    [message] = server.sent()
    assert "exited with status 1 and is being restarted" in message["text"]

    server.wait(minutes=11)  # 31 minutes after the alert
    server.alert()

    assert len(server.sent()) == 2


def test_a_crash_after_the_bot_ran_fine_for_a_while_is_reported_at_once(server: Server) -> None:
    server.crashing()
    server.alert()

    server.wait(minutes=11)
    server.alert()

    assert len(server.sent()) == 2


def test_a_bot_that_stops_for_good_while_a_crash_is_reported_is_reported_too(
    server: Server,
) -> None:
    server.crashing()

    # It fails again while the alert is being sent, and is not restarted this time.
    server.alert(
        FAKE_WHILE_SENDING='echo failed > "$FAKE_UNIT/ActiveState"; '
        'echo 78 > "$FAKE_UNIT/ExecMainStatus"'
    )

    restarting, stopped = server.sent()
    assert "is being restarted" in restarting["text"]
    assert "exited with status 78 and was not restarted" in stopped["text"]


def test_an_alert_that_could_not_be_sent_is_tried_at_the_next_failure(server: Server) -> None:
    server.crashing()

    failed = server.alert(FAKE_CURL_FAILS="yes")
    retried = server.alert()

    assert failed.returncode == 1
    assert "chat not found" in failed.stderr
    assert retried.returncode == 0
    assert len(server.sent()) == 2


def test_alerts_turned_on_during_a_crash_loop_report_the_next_crash(server: Server) -> None:
    server.crashing()
    server.alert(ALERT_CHAT_ID="")
    server.alert(ALERT_CHAT_ID="")

    server.alert()

    assert len(server.sent()) == 1


def test_without_a_chat_id_alerts_are_off(server: Server) -> None:
    result = server.alert(ALERT_CHAT_ID="")

    assert result.returncode == 0
    assert server.sent() == []


@pytest.mark.parametrize("chat_id", ["-1001234567890", "5067-69428", "@someone"])
def test_only_a_persons_id_is_accepted(server: Server, chat_id: str) -> None:
    """A group would show the log lines, and the lists in them, to everyone in it."""
    result = server.alert(ALERT_CHAT_ID=chat_id)

    assert result.returncode == 1
    assert "digits only" in result.stderr
    assert server.sent() == []


def test_long_log_lines_still_fit_a_telegram_message(server: Server) -> None:
    lines = "\n".join("Ошибка " + "é" * 1000 for _ in range(30))

    server.alert(FAKE_LOG=lines)

    [message] = server.sent()
    assert len(message["text"]) < 4096
    assert message["text"].count("Ошибка") == 12
