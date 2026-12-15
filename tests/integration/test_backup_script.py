"""deploy/backup.sh, run as the backup service runs it, against a real SQLite file."""

import gzip
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "backup.sh"
DAY = 24 * 60 * 60

pytestmark = pytest.mark.skipif(
    shutil.which("sqlite3") is None, reason="the script needs the sqlite3 command"
)


def back_up(database_url: str, backup_dir: Path) -> subprocess.CompletedProcess[str]:
    env = {"PATH": os.environ["PATH"], "DATABASE_URL": database_url, "BACKUP_DIR": str(backup_dir)}
    return subprocess.run(  # noqa: S603 - our own script, fixed arguments
        ["/bin/sh", str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )


def test_a_backup_can_be_restored_and_old_ones_are_pruned(tmp_path: Path) -> None:
    database = tmp_path / "checklist_bot.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE lists (name TEXT)")
        connection.execute("INSERT INTO lists VALUES ('Groceries')")
    backups = tmp_path / "backups"
    backups.mkdir()
    stale, recent = backups / "checklist_bot-old.db.gz", backups / "checklist_bot-new.db.gz"
    for path, age_days in ((stale, 20), (recent, 3)):
        path.write_bytes(b"")
        then = time.time() - age_days * DAY
        os.utime(path, (then, then))

    result = back_up(f"sqlite+aiosqlite:///{database}", backups)

    assert result.returncode == 0, result.stderr
    [new] = set(backups.glob("checklist_bot-2*.db.gz"))
    restored = tmp_path / "restored.db"
    restored.write_bytes(gzip.decompress(new.read_bytes()))
    with sqlite3.connect(restored) as connection:
        assert connection.execute("SELECT name FROM lists").fetchall() == [("Groceries",)]
    assert not stale.exists()
    assert recent.exists()


def make_database(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE lists (name TEXT)")


def test_before_the_first_start_there_is_nothing_to_back_up(tmp_path: Path) -> None:
    result = back_up(f"sqlite+aiosqlite:///{tmp_path / 'missing.db'}", tmp_path / "backups")

    assert result.returncode == 0
    assert not (tmp_path / "backups").exists()


def test_a_database_gone_after_earlier_backups_is_an_error(tmp_path: Path) -> None:
    database, backups = tmp_path / "checklist_bot.db", tmp_path / "backups"
    make_database(database)
    assert back_up(f"sqlite+aiosqlite:///{database}", backups).returncode == 0
    database.unlink()

    result = back_up(f"sqlite+aiosqlite:///{database}", backups)

    assert result.returncode == 1
    assert "missing" in result.stderr


def test_options_in_the_url_do_not_hide_the_database(tmp_path: Path) -> None:
    database, backups = tmp_path / "checklist_bot.db", tmp_path / "backups"
    make_database(database)

    result = back_up(f"sqlite+aiosqlite:///{database}?timeout=30", backups)

    assert result.returncode == 0, result.stderr
    assert len(list(backups.glob("checklist_bot-*.db.gz"))) == 1


def test_a_backup_waits_for_a_write_in_progress(tmp_path: Path) -> None:
    database, backups = tmp_path / "checklist_bot.db", tmp_path / "backups"
    make_database(database)
    writing, done = threading.Event(), threading.Event()

    def write_for_a_while() -> None:
        connection = sqlite3.connect(database, isolation_level=None)
        connection.execute("BEGIN EXCLUSIVE")
        writing.set()
        done.wait(timeout=0.5)
        connection.execute("COMMIT")
        connection.close()

    writer = threading.Thread(target=write_for_a_while)
    writer.start()
    writing.wait()
    try:
        result = back_up(f"sqlite+aiosqlite:///{database}", backups)
    finally:
        done.set()
        writer.join()

    assert result.returncode == 0, result.stderr
    assert [path.suffix for path in backups.iterdir()] == [".gz"]  # nothing half-written


@pytest.mark.parametrize(
    "database_url",
    ["sqlite+aiosqlite:///./checklist_bot.db", "postgresql+asyncpg://bot@localhost/lists", ""],
)
def test_a_database_it_cannot_find_for_sure_is_refused(tmp_path: Path, database_url: str) -> None:
    result = back_up(database_url, tmp_path / "backups")

    assert result.returncode == 1
    assert "DATABASE_URL" in result.stderr
