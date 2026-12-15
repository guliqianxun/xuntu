"""Only one reader process can write a data directory."""

import subprocess
import sys

import pytest

from xuntu.core.data_lock import DataLockError, application_locks


def try_child_lock(path):
    return subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; from xuntu.core.data_lock import application_locks; "
            "lock = application_locks(Path(sys.argv[1])); "
            "lock.__enter__(); lock.__exit__(None,None,None)",
            str(path),
        ],
        capture_output=True,
        timeout=10,
    )


def test_second_reader_cannot_open_same_data_directory(tmp_path):
    other = tmp_path / "other"
    with application_locks(tmp_path):
        assert try_child_lock(tmp_path).returncode != 0
        assert try_child_lock(other).returncode == 0
    assert try_child_lock(tmp_path).returncode == 0


def test_lock_released_after_error(tmp_path):
    with pytest.raises(ValueError), application_locks(tmp_path):
        raise ValueError("reader failed")
    assert try_child_lock(tmp_path).returncode == 0


def test_lock_symlink_is_rejected_without_touching_target(tmp_path):
    target = tmp_path / "human-file"
    target.write_text("preserve", encoding="utf-8")
    try:
        (tmp_path / ".xuntu-server.lock").symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege unavailable")
        raise
    with pytest.raises(DataLockError), application_locks(tmp_path):
        pytest.fail("symbolic link accepted")
    assert target.read_text(encoding="utf-8") == "preserve"
