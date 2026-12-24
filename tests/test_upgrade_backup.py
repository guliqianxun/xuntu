"""Before an upgrade writes anything, the old library is kept next to it, so one can go back."""

import json
import logging
import shutil
import sqlite3
from collections import namedtuple
from contextlib import closing
from pathlib import Path

import pytest

from xuntu import main
from xuntu.core import schema_migrations, upgrade_backup

LATEST = schema_migrations.LATEST_SCHEMA_VERSION
OLD = LATEST - 1
FIRST = f"xuntu-v{OLD}-20200101-000000.sqlite3"


@pytest.fixture
def data(tmp_path, monkeypatch) -> Path:
    """A data directory whose library the version before this one made, with one paper in it."""
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    with monkeypatch.context() as old:
        old.setattr(schema_migrations, "LATEST_SCHEMA_VERSION", OLD)
        old.setattr(schema_migrations, "MIGRATIONS", schema_migrations.MIGRATIONS[:-1])
        main.init_db()
    with closing(main.connect()) as db, db:
        db.execute("INSERT INTO papers VALUES ('synthetic', ?)", (json.dumps({"id": "synthetic"}),))
    return tmp_path / "data"


def kept(data: Path) -> list[Path]:
    folder = data / upgrade_backup.FOLDER
    return sorted(folder.iterdir()) if folder.exists() else []


def contents(database: Path) -> dict[str, list]:
    with closing(sqlite3.connect(database)) as db:
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        found = {n: sorted(map(repr, db.execute(f'SELECT * FROM "{n}"'))) for n in names}
        found["user_version"] = [db.execute("PRAGMA user_version").fetchone()[0]]
    return found


def version(database: Path) -> int:
    return contents(database)["user_version"][0]


def test_an_upgrade_keeps_the_library_as_it_was(data):
    with closing(main.connect()) as db, db:
        db.execute("DROP TABLE library_instance")  # made at start, before the migrations
    before = contents(data / "xuntu.sqlite3")
    main.init_db()
    [copy] = kept(data)
    assert copy.name.startswith(f"xuntu-v{OLD}-")
    assert contents(copy) == before
    assert version(data / "xuntu.sqlite3") == LATEST
    main.init_db()
    assert kept(data) == [copy], "a start with nothing to upgrade keeps nothing"


def test_a_new_library_keeps_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    main.init_db()
    assert not (tmp_path / "data" / upgrade_backup.FOLDER).exists()
    # An empty file, as a first start stopped at once leaves it.
    monkeypatch.setattr(main, "DATA", tmp_path / "stopped")
    (tmp_path / "stopped").mkdir()
    (tmp_path / "stopped" / "xuntu.sqlite3").touch()
    main.init_db()
    assert not (tmp_path / "stopped" / upgrade_backup.FOLDER).exists()


def test_what_is_still_in_the_log_is_kept_too(data):
    with closing(main.connect()) as reader:  # an open connection: the log is not merged at close
        reader.execute("SELECT * FROM papers").fetchall()
        with closing(main.connect()) as db, db:
            db.execute("INSERT INTO papers VALUES ('only-in-the-log', '{}')")
        assert (data / "xuntu.sqlite3-wal").stat().st_size > 0
        upgrade_backup.keep_library_before_upgrade(data / "xuntu.sqlite3")
    [copy] = kept(data)
    assert any("only-in-the-log" in row for row in contents(copy)["papers"])


def test_upgrades_that_keep_failing_leave_the_readers_data_in_every_copy(data, monkeypatch):
    before = contents(data / "xuntu.sqlite3")
    stamps = iter(f"2026010{day}-000000" for day in range(1, 9))
    monkeypatch.setattr(upgrade_backup, "_stamp", lambda: next(stamps))

    def stop(_db):
        raise RuntimeError("stopped here")

    *done, (number, name, _) = schema_migrations.MIGRATIONS
    with monkeypatch.context() as failing:
        failing.setattr(schema_migrations, "MIGRATIONS", (*done, (number, name, stop)))
        for _ in range(upgrade_backup.KEEP + 2):
            with pytest.raises(RuntimeError, match="stopped here"):
                main.init_db()
    copies = kept(data)
    assert len(copies) == upgrade_backup.KEEP
    for copy in copies:
        now = contents(copy)
        assert {table: now[table] for table in before} == before
    main.init_db()
    assert version(data / "xuntu.sqlite3") == LATEST


def test_only_the_oldest_copy_goes_and_nothing_else(data):
    folder = data / upgrade_backup.FOLDER
    folder.mkdir()
    others = ["mine.sqlite3", f"{FIRST}.bak", f"copy of {FIRST}"]
    # By time, not by name: v9 sorts after v10.
    copies = [
        "xuntu-v9-20200101-000000.sqlite3",
        "xuntu-v10-20200102-000000.sqlite3",
        "xuntu-v8-20200103-000000.sqlite3",
    ]
    for name in others + copies:
        (folder / name).write_text(name, encoding="utf-8")
    main.init_db()
    names = {path.name for path in kept(data)}
    assert names >= {*others, *copies[1:]}
    assert copies[0] not in names
    assert len(names) == len(others) + upgrade_backup.KEEP


def test_the_new_copy_stays_when_the_clock_went_back(data, monkeypatch):
    folder = data / upgrade_backup.FOLDER
    folder.mkdir()
    for day in (1, 2, 3):
        (folder / f"xuntu-v1-2099010{day}-000000.sqlite3").touch()
    monkeypatch.setattr(upgrade_backup, "_stamp", lambda: "20200101-000000")
    main.init_db()
    assert version(folder / FIRST) == OLD


def test_an_unfinished_copy_is_not_taken_for_one(data, monkeypatch, caplog):
    monkeypatch.setattr(upgrade_backup, "_is_library", lambda *_: False)
    main.init_db()
    assert kept(data) == []
    assert "library not kept before the upgrade" in caplog.text
    assert version(data / "xuntu.sqlite3") == LATEST


def test_a_folder_that_cannot_be_written_does_not_stop_the_start(data, caplog):
    (data / upgrade_backup.FOLDER).write_text("not a folder", encoding="utf-8")
    main.init_db()
    assert "library not kept before the upgrade" in caplog.text
    assert version(data / "xuntu.sqlite3") == LATEST


Usage = namedtuple("Usage", "total used free")


def test_too_little_space_leaves_it_to_the_upgrade(data, monkeypatch, caplog):
    size = (data / "xuntu.sqlite3").stat().st_size
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Usage(size * 9, size * 8, size))
    main.init_db()
    assert kept(data) == []
    assert "not enough free space" in caplog.text
    assert version(data / "xuntu.sqlite3") == LATEST


def test_free_space_that_cannot_be_read_is_no_reason_not_to_keep(data, monkeypatch, caplog):
    def fail(_):
        raise OSError("no answer")

    monkeypatch.setattr(shutil, "disk_usage", fail)
    with caplog.at_level(logging.WARNING):
        main.init_db()
    assert len(kept(data)) == 1
    assert caplog.records == []
