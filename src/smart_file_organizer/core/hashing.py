"""SHA-256 content checks shared by duplicate detection, moves, undo and recovery.

Size, timestamp and file ID identify a file without reading it, but they cannot
tell apart two versions of the content that share all three. When the user opts
in, a move records the SHA-256 of what it moved so later steps can compare the
content itself. Reading is cancellable per chunk: one large file on a slow disk
must not hold up Stop or closing the window.
"""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import IO

from smart_file_organizer.core.cancellation import Cancellation
from smart_file_organizer.core.fileops import SourceChangedError, open_read_no_follow
from smart_file_organizer.core.scanner import file_identity

READ_CHUNK_BYTES = 1024 * 1024


class HashCancelled(Exception):
    """Cancellation arrived while a file was being hashed."""


def digest_stream(handle: IO[bytes], limit: int | None = None, *, cancel_event: Cancellation | None = None) -> str:
    """SHA-256 of the first ``limit`` bytes of ``handle``, or of everything when ``limit`` is None."""
    digest = hashlib.sha256()
    remaining = limit
    while remaining is None or remaining > 0:
        if cancel_event is not None and cancel_event.is_set():
            raise HashCancelled()
        chunk = handle.read(READ_CHUNK_BYTES if remaining is None else min(READ_CHUNK_BYTES, remaining))
        if not chunk:
            break
        digest.update(chunk)
        if remaining is not None:
            remaining -= len(chunk)
    return digest.hexdigest()


def hash_file_at(
    path: Path,
    *,
    expected_size: int | None = None,
    expected_modified_ns: int | None = None,
    expected_identity: str | None = None,
    cancel_event: Cancellation | None = None,
) -> str:
    """Hash the regular file at ``path``, refusing links and files that change while being read.

    The ``expected_*`` values bind the result to one approved file: a replacement
    raises :class:`SourceChangedError` rather than returning another file's hash.
    """
    handle, before = open_read_no_follow(path)
    with handle:
        if not stat.S_ISREG(before.st_mode):
            raise SourceChangedError("Not a regular file; its content was not checked", path)
        if (
            (expected_size is not None and before.st_size != expected_size)
            or (expected_modified_ns is not None and before.st_mtime_ns != expected_modified_ns)
            or (expected_identity is not None and file_identity(before, path) != expected_identity)
        ):
            raise SourceChangedError("The file changed before its content could be checked", path)
        digest = digest_stream(handle, cancel_event=cancel_event)
        after = os.fstat(handle.fileno())
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise SourceChangedError("The file changed while its content was being checked", path)
    return digest
