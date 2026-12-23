"""Hold an exclusive OS lock for the lifetime of a writable app instance."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import IO

logger = logging.getLogger(__name__)

# This small file is used to prevent two app windows from writing the same data at once.
LOCK_FILE_NAME = "instance.lock"
# The Windows installer looks for this name (AppMutex in packaging/windows/installer.iss).
RUNNING_MUTEX_NAME = "SmartFileOrganizer-running"


def try_acquire_instance_lock(data_dir: Path) -> IO[bytes] | None:
    """Try to become the primary instance for ``data_dir``.

    Returns the open lock-file handle (keep it referenced for the process
    lifetime) or None when another live instance already holds the lock.
    """
    # Place the lock beside the data it protects.
    path = data_dir / LOCK_FILE_NAME
    # Keep the file open for as long as this app instance holds the lock.
    try:
        handle = open(path, "a+b")  # noqa: SIM115 - intentionally kept open for process lifetime
    except OSError:
        # If the file cannot be opened, do not start with unprotected data.
        logger.warning("Could not open instance lock file %s; startup refused", path)
        return None
    try:
        # Windows and other systems use different ways to lock a file.
        if os.name == "nt":
            import msvcrt

            # Lock the first byte without waiting for another app instance to finish.
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            # Request an exclusive lock without waiting if it is already taken.
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        # Close the file if the lock could not be obtained.
        logger.info("Could not acquire the exclusive instance lock for %s; startup refused", data_dir)
        handle.close()
        return None
    # The caller must keep this open until it has finished using the data.
    return handle


def announce_running() -> int | None:
    """Tell the Windows installer that the app is open, so it never replaces files under a move.

    Returns the mutex handle, which Windows releases when the process ends. Failing to
    create it is harmless: the installer then only loses its early warning.
    """
    if sys.platform != "win32":
        return None
    import ctypes

    create_mutex = ctypes.WinDLL("kernel32", use_last_error=True).CreateMutexW
    create_mutex.restype = ctypes.c_void_p
    create_mutex.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    handle = create_mutex(None, 0, RUNNING_MUTEX_NAME)
    if not handle:
        logger.warning("Could not announce the running app to the installer (error %d)", ctypes.get_last_error())
    return handle
