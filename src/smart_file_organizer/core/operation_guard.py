"""Process-local coordination for file operations and maintenance of their journal."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from smart_file_organizer.core.boundary import storage_identity
from smart_file_organizer.utils.paths import normalise

# Protect the shared list of active work when several tasks run at once.
_guard = threading.Lock()
_active: dict[Path, tuple[str | None, set[str]]] = {}
_clearing = False


@contextmanager
def operation_lock(root: Path | str) -> Iterator[bool]:
    """Nonblocking: independent trees can move in parallel, but overlapping ones cannot."""
    # Find the real folder before checking whether other work uses it.
    key = Path(normalise(root))
    # Remember folder identifiers to catch different paths to the same folder.
    root_identity = _identity(key)
    ancestors = {identity for parent in key.parents if (identity := _identity(parent)) is not None}
    with _guard:
        # Refuse work while history is being cleared or another task uses the same folders.
        acquired = not _clearing and not any(
            # Either tree containing the other means their operations could collide.
            key.is_relative_to(other)
            or other.is_relative_to(key)
            # These checks also catch different paths that point to the same folder.
            or (root_identity is not None and (root_identity == other_id or root_identity in other_ancestors))
            or (other_id is not None and other_id in ancestors)
            for other, (other_id, other_ancestors) in _active.items()
        )
        # Remember successful requests; otherwise tell the caller the folder is busy.
        if acquired:
            _active[key] = (root_identity, ancestors)
    try:
        yield acquired
    finally:
        # Mark the folder free again, even if the work fails.
        if acquired:
            with _guard:
                del _active[key]


@contextmanager
def history_clear_lock() -> Iterator[None]:
    """Reserve an idle journal until the history deletion transaction finishes."""
    # Block new work until the history has been deleted.
    global _clearing
    with _guard:
        # Do not delete history while another task may still need it.
        if _active or _clearing:
            raise RuntimeError("History cannot be cleared while a file operation is running. Wait and try again.")
        _clearing = True
    try:
        yield
    finally:
        with _guard:
            _clearing = False


def _identity(path: Path) -> str | None:
    try:
        return storage_identity(path.stat())
    except OSError:
        # If the folder cannot be inspected, its identifier is not available.
        return None
