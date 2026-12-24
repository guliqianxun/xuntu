"""Before an upgrade changes the library, keep the database as it was, for going back.

A version refuses a library a later one has upgraded, so without this copy there is no way back.
Only the database is kept: papers' own files (PDFs, highlights on them) stay where they are.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from xuntu.core import schema_migrations
from xuntu.core.schema_migrations import _read_user_version

logger = logging.getLogger(__name__)

FOLDER = "upgrade-backups"
KEEP = 3
#: The copy and the upgrade after it both need room: with less than this many times the library's
#: size free, the room is left to the upgrade.
FREE_SPACE_FACTOR = 2
_KEPT_NAME = re.compile(r"xuntu-v[0-9]+-([0-9]{8}-[0-9]{6})\.sqlite3")
_UNFINISHED = "unfinished.tmp"


def keep_library_before_upgrade(database: Path) -> None:
    """Copy the library if this start will upgrade it. Failing to is logged and stops nothing."""
    if not database.is_file():
        return
    folder = database.parent / FOLDER
    try:
        with closing(sqlite3.connect(database, timeout=15)) as db:
            version = _read_user_version(db)
            tables = db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
            if version >= schema_migrations.LATEST_SCHEMA_VERSION or not tables:
                return
            if not _has_room(db, database.parent):
                logger.warning("library not kept before the upgrade: not enough free space")
                return
            folder.mkdir(exist_ok=True)
            target = folder / f"xuntu-v{version}-{_stamp()}.sqlite3"
            _copy(db, target, version)
        _remove_oldest(folder, target)
    except (OSError, sqlite3.Error) as error:
        logger.warning("library not kept before the upgrade: %s", error)


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _has_room(db: sqlite3.Connection, where: Path) -> bool:
    pages, size = (
        db.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "page_size")
    )
    try:
        free = shutil.disk_usage(where).free
    except OSError:
        return True
    return bool(free >= FREE_SPACE_FACTOR * pages * size)


def _copy(db: sqlite3.Connection, target: Path, version: int) -> None:
    unfinished = target.with_name(_UNFINISHED)
    try:
        unfinished.unlink(missing_ok=True)  # left by a start that was stopped
        with closing(sqlite3.connect(unfinished)) as copy:
            db.backup(copy)
        if not _is_library(unfinished, version):
            raise sqlite3.DatabaseError("the copy cannot be read back")
        os.replace(unfinished, target)
    finally:
        unfinished.unlink(missing_ok=True)


def _is_library(path: Path, version: int) -> bool:
    with closing(sqlite3.connect(path)) as copy:
        tables = copy.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        return bool(tables) and _read_user_version(copy) == version


def _remove_oldest(folder: Path, newest: Path) -> None:
    """Keep the last few, by the time in the name; `newest` stays whatever the clock said."""
    others = sorted(
        (match[1], path)
        for path in folder.iterdir()
        if path != newest and (match := _KEPT_NAME.fullmatch(path.name)) and path.is_file()
    )
    for _, path in others[: max(0, len(others) - (KEEP - 1))]:
        try:
            path.unlink()
        except OSError as error:
            logger.warning("old library copy not removed: %s", error)
