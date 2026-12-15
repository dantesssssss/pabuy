"""The systemd units in deploy/: every failure reaches the admin, every script can run."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
ON_SERVER = "/opt/checklist-bot/deploy/"
ALERT_UNIT = DEPLOY / "checklist-bot-alert@.service"
UNITS = sorted([*DEPLOY.glob("*.service"), *DEPLOY.glob("*.timer")])
SERVICES = [path for path in UNITS if path.suffix == ".service" and path != ALERT_UNIT]


def unit_section(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index("[Unit]")
    end = next(i for i, line in enumerate(lines[start + 1 :], start + 1) if line.startswith("["))
    return lines[start:end]


def scripts_run_by_units() -> list[Path]:
    """The deploy/ scripts that units start (ExecStart= and the like)."""
    commands = (
        line.split("=", 1)[1].split()[0].lstrip("-@:+!")
        for unit in UNITS
        for line in unit.read_text(encoding="utf-8").splitlines()
        if line.startswith("Exec")
    )
    return sorted(
        {DEPLOY / cmd.removeprefix(ON_SERVER) for cmd in commands if cmd.startswith(ON_SERVER)}
    )


@pytest.mark.parametrize("service", SERVICES, ids=lambda path: path.name)
def test_every_service_reports_its_failures(service: Path) -> None:
    assert "OnFailure=checklist-bot-alert@%n.service" in unit_section(service)


def test_the_alert_does_not_report_its_own_failures() -> None:
    """A failing alert that started another alert would loop."""
    assert not any(line.startswith("OnFailure=") for line in unit_section(ALERT_UNIT))


@pytest.mark.parametrize("script", scripts_run_by_units(), ids=lambda path: path.name)
def test_every_script_a_unit_runs_is_executable(script: Path) -> None:
    """Otherwise systemd fails it with 203/EXEC, and a failed alert reports nothing."""
    assert os.access(script, os.X_OK)


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="needs systemd, as in CI")
def test_systemd_knows_every_setting_in_the_units() -> None:
    """systemd ignores a setting it does not know with only a warning, so a misspelt condition
    or sandbox option would silently do nothing."""
    result = subprocess.run(  # noqa: S603 - fixed arguments
        ["systemd-analyze", "verify", *map(str, UNITS)],  # noqa: S607 - found on PATH
        capture_output=True,
        text=True,
        check=False,
    )

    unknown = re.compile(r"Unknown (key name|section)|Failed to parse")
    assert [line for line in result.stderr.splitlines() if unknown.search(line)] == []
