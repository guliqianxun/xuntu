"""Allow one reader service to write a data directory at a time."""

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class DataLockError(RuntimeError):
    """A data directory is busy or cannot be locked safely."""


@contextmanager
def _descriptor_lock(descriptor: int, shared: bool) -> Iterator[None]:
    if os.name != "nt":
        import fcntl

        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        return

    import ctypes
    import msvcrt
    from ctypes import wintypes

    class Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.POINTER(Overlapped)
    kernel.LockFileEx.argtypes = [wintypes.HANDLE, *([wintypes.DWORD] * 4), pointer]
    kernel.LockFileEx.restype = wintypes.BOOL
    kernel.UnlockFileEx.argtypes = [wintypes.HANDLE, *([wintypes.DWORD] * 3), pointer]
    kernel.UnlockFileEx.restype = wintypes.BOOL
    overlap = Overlapped()
    handle = msvcrt.get_osfhandle(descriptor)
    # FAIL_IMMEDIATELY | EXCLUSIVE_LOCK.
    flags = 1 | (0 if shared else 2)
    if not kernel.LockFileEx(handle, flags, 0, 1, 0, ctypes.byref(overlap)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not kernel.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(overlap)):
            raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def _file_lock(directory: Path, name: str, shared: bool) -> Iterator[None]:
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if path.is_symlink():
        raise DataLockError(f"Lock file must not be a symbolic link: {path}")
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as error:
        raise DataLockError(f"Cannot open the data lock: {directory}") from error
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise DataLockError(f"Lock path is not a regular file: {path}")
        try:
            with _descriptor_lock(descriptor, shared):
                yield
        except OSError as error:
            raise DataLockError(
                f"Data is in use: {directory}. Stop the other reader service."
            ) from error
    finally:
        os.close(descriptor)


@contextmanager
def application_locks(data: Path) -> Iterator[None]:
    # Keep the lock inode in place so another process cannot lock a replacement.
    with _file_lock(data, ".xuntu-server.lock", False):
        yield
