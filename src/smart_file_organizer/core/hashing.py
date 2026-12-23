"""Optional SHA-256 content verification for files being moved.

Metadata checks (device, inode, size, modification time) cannot distinguish a
replacement file that reuses the same inode and reproduces the same size and
timestamp. A content hash can: two different byte strings do not produce the
same SHA-256 digest (for practical purposes).

Hashing is opt-in (see the ``verify_content_hashes`` setting) because it reads
every byte of every file before and after moving it, which is slow for large
files and on slow disks. When a hash was recorded for an operation, recovery
and undo always check against that recorded hash, because the cost has
already been paid once and the check is what makes those operations safe to
retry.

Everything here reads through a no-follow handle and re-validates the file
through that handle before and after reading, so a file swapped in after the
scan is detected instead of being hashed under a false identity.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import stat
import threading
from pathlib import Path

from smart_file_organizer.core.fileops import open_read_no_follow
from smart_file_organizer.core.scanner import file_identity

READ_CHUNK_BYTES = 1024 * 1024


class HashVerificationError(RuntimeError):
    """A file could not be hashed or verified."""


class FileChangedDuringHashError(HashVerificationError):
    """The file changed while it was being read, so the digest proves nothing."""


class HashCancelledError(HashVerificationError):
    """Cancellation arrived while a file was being hashed."""


def sha256_of_file(
    path: Path | str,
    *,
    expected_size: int | None = None,
    expected_modified_ns: int | None = None,
    expected_file_id: str | None = None,
    cancel_event: threading.Event | None = None,
) -> str:
    """Return the SHA-256 hex digest of ``path``.

    The file is opened without following a symbolic link. When expectations
    are given, the opened handle must match them (regular file, size,
    modification time and file identity) both before and after reading;
    otherwise :class:`FileChangedDuringHashError` is raised and no digest is
    returned. Cancellation is checked between chunks, so a multi-gigabyte
    file on a slow disk cannot delay a stop indefinitely.
    """
    path = Path(path)
    handle, stats = open_read_no_follow(path)
    try:
        if not _matches(stats, path, expected_size, expected_modified_ns, expected_file_id):
            raise FileChangedDuringHashError(f"File changed before hashing: {path}")
        digest = hashlib.sha256()
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise HashCancelledError(f"Hashing cancelled: {path}")
            chunk = handle.read(READ_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
        after = os.fstat(handle.fileno())
    finally:
        handle.close()
    if not _matches(after, path, expected_size, expected_modified_ns, expected_file_id):
        raise FileChangedDuringHashError(f"File changed while hashing: {path}")
    if (after.st_size, after.st_mtime_ns) != (stats.st_size, stats.st_mtime_ns):
        raise FileChangedDuringHashError(f"File changed while hashing: {path}")
    return digest.hexdigest()


def digest_matches(
    path: Path | str,
    expected_digest: str,
    *,
    expected_size: int | None = None,
    expected_modified_ns: int | None = None,
    expected_file_id: str | None = None,
    cancel_event: threading.Event | None = None,
) -> bool:
    """True when the file at ``path`` hashes to ``expected_digest``."""
    actual = sha256_of_file(
        path,
        expected_size=expected_size,
        expected_modified_ns=expected_modified_ns,
        expected_file_id=expected_file_id,
        cancel_event=cancel_event,
    )
    return hmac.compare_digest(actual, expected_digest.lower())


def _matches(
    stats: os.stat_result,
    path: Path,
    expected_size: int | None,
    expected_modified_ns: int | None,
    expected_file_id: str | None,
) -> bool:
    if not stat.S_ISREG(stats.st_mode):
        return False
    if expected_size is not None and stats.st_size != expected_size:
        return False
    if expected_modified_ns is not None and stats.st_mtime_ns != expected_modified_ns:
        return False
    return expected_file_id is None or file_identity(stats, path) == expected_file_id
