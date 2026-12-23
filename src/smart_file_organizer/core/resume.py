"""Resumable recovery: finish a batch that did not finish cleanly.

Recovery guidance (``core.recovery``) is read-only: it tells the user where
each file is. This module is the next step: it acts, but only on files it can
prove are still the files recorded in history.

A recorded move is resumed only when exactly one of these is true:

* **Move** - the file is still at its original location, matches the recorded
  size, modification time and file identity (and the recorded content hash,
  when one exists), and the destination is free. It is moved with the same
  no-overwrite primitive as a normal organize run.
* **Complete interrupted link** - the file is at both locations and both names
  are the same storage object (the original run created the destination link
  and stopped before removing the original name). Finishing removes only the
  original name, after re-verifying both names still refer to that object.
* **Reconcile** - the file is only at the destination and matches the record.
  The move evidently finished but was not recorded; the record is corrected
  and the file is not moved again.

Everything else is left exactly as it is and reported: a file at both
locations as two different files, a file that changed since it was recorded,
a destination occupied by something else, or a file at neither location.
Resuming never deletes a file it did not create, never overwrites, and never
trusts paths alone: every candidate is reclassified immediately before it is
acted on, under the same per-folder lock as organize and undo.

Undo that stopped partway (``undo_partial``, a failed undo, or an undo whose
outcome was never recorded) resumes through the existing guarded undo, which
re-checks every file before touching any of them.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from smart_file_organizer.core.hashing import HashCancelledError, HashVerificationError, sha256_of_file
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import (
    OP_MOVE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_PENDING,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    UNDO_FAILED,
    UNDO_PENDING,
    BatchRecord,
    OperationRecord,
)
from smart_file_organizer.core.operation_guard import operation_lock
from smart_file_organizer.core.scanner import describe_os_error, file_identity
from smart_file_organizer.utils.paths import is_link_like, is_within

if TYPE_CHECKING:
    from smart_file_organizer.core.undo import UndoResult

logger = logging.getLogger(__name__)

# Candidate statuses for a forward resume. Skipped operations are included
# because a skip caused by cancellation (or by a destination that has since
# been freed) is exactly what resume is for; skips with no destination ever
# recorded are classified as blocked and left alone.
RESUMABLE_STATUSES = (STATUS_PENDING, STATUS_INTERRUPTED, STATUS_FAILED, STATUS_SKIPPED)

ACTION_MOVE = "move"
ACTION_COMPLETE_LINK = "complete_link"
ACTION_RECONCILE = "reconcile"

RESUME_STATUS_READY = "ready"
RESUME_STATUS_BLOCKED = "blocked"


class ResumeError(RuntimeError):
    """The batch cannot be resumed at all (unknown batch, dry run, locked folder)."""


@dataclass(frozen=True)
class ResumeItem:
    """One recorded move, classified against the filesystem right now."""

    operation: OperationRecord
    action: str | None  # ACTION_* when ready, None when blocked
    status: str  # RESUME_STATUS_READY or RESUME_STATUS_BLOCKED
    reason: str = ""

    @property
    def ready(self) -> bool:
        return self.status == RESUME_STATUS_READY


@dataclass(frozen=True)
class ResumePreview:
    batch: BatchRecord
    items: tuple[ResumeItem, ...]

    @property
    def ready_items(self) -> tuple[ResumeItem, ...]:
        return tuple(item for item in self.items if item.ready)

    @property
    def blocked_items(self) -> tuple[ResumeItem, ...]:
        return tuple(item for item in self.items if not item.ready)


@dataclass(frozen=True)
class ResumeResult:
    batch_id: str
    moved: int
    completed_links: int
    reconciled: int
    failed: int
    skipped: int
    messages: tuple[str, ...] = ()
    cancelled: bool = False

    @property
    def resolved(self) -> int:
        return self.moved + self.completed_links + self.reconciled


def preview_resume(batch_id: str, history: HistoryRepository) -> ResumePreview:
    """Classify every resumable move of a batch without changing anything.

    Read-only. Content hashes recorded by the original move are checked here
    (that is the point of having recorded them); hashing is not started for
    operations that have no recorded hash, because that decision belongs to
    the run itself, which re-checks again immediately before acting.
    """
    batch = _require_batch(batch_id, history)
    root = Path(batch.root_path)
    items = tuple(
        _classify(operation, root)
        for operation in history.list_operations(batch_id)
        if operation.op_type == OP_MOVE and operation.status in RESUMABLE_STATUSES
    )
    return ResumePreview(batch=batch, items=items)


def resume_batch(
    batch_id: str,
    history: HistoryRepository,
    *,
    cancel_event: threading.Event | None = None,
    verify_content_hash: bool = False,
) -> ResumeResult:
    """Finish the unfinished moves of a batch, safely, one file at a time.

    Only files still matching their history record are moved or reconciled;
    everything else is skipped with a reason and left untouched. The batch
    status is rewritten to summarise what this resume did.
    """
    batch = _require_batch(batch_id, history)
    with operation_lock(batch.root_path) as acquired:
        if not acquired:
            raise ResumeError("Another file operation is already running for this folder; nothing was resumed.")
        return _resume_batch_locked(
            batch_id, history, cancel_event=cancel_event, verify_content_hash=verify_content_hash
        )


def resume_or_undo(
    batch_id: str,
    history: HistoryRepository,
    *,
    cancel_event: threading.Event | None = None,
    verify_content_hash: bool = False,
) -> ResumeResult | UndoResult:
    """Resume an unfinished undo when one is outstanding, else resume forward.

    A batch whose undo stopped partway (``undo_partial``, or any operation
    with a failed/unrecorded undo) is finished by retrying the guarded undo:
    it re-checks every file before moving any of them, so a file fixed by
    hand since the failed undo is picked up and a changed file still blocks.
    Otherwise the unfinished forward moves are resumed.
    """
    batch = _require_batch(batch_id, history)
    operations = history.list_operations(batch_id)
    undo_unresolved = any(
        op.op_type == OP_MOVE and op.status == STATUS_SUCCESS and op.undo_status in (UNDO_FAILED, UNDO_PENDING)
        for op in operations
    )
    if undo_unresolved or batch.status == "undo_partial":
        from smart_file_organizer.core.undo import undo_batch

        return undo_batch(batch_id, history, cancel_event=cancel_event, verify_content_hash=verify_content_hash)
    return resume_batch(batch_id, history, cancel_event=cancel_event, verify_content_hash=verify_content_hash)


def _require_batch(batch_id: str, history: HistoryRepository) -> BatchRecord:
    batch = history.get_batch(batch_id)
    if batch is None:
        raise ResumeError("That batch no longer exists in history.")
    if batch.dry_run:
        raise ResumeError("A dry run changed nothing, so there is nothing to resume.")
    return batch


def _resume_batch_locked(
    batch_id: str,
    history: HistoryRepository,
    *,
    cancel_event: threading.Event | None,
    verify_content_hash: bool,
) -> ResumeResult:
    preview = preview_resume(batch_id, history)
    root = Path(preview.batch.root_path)

    moved = completed_links = reconciled = failed = skipped = blocked_count = 0
    cancelled = False
    messages: list[str] = []

    for item in preview.items:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            skipped += 1
            messages.append(f"Not resumed {Path(item.operation.source_path or '').name}: cancelled")
            continue
        # Re-read the operation and reclassify it now: earlier files in this
        # same run (or another program) may have changed the ground truth
        # since the preview at the top of the loop.
        operation = _fresh_operation(history, batch_id, item.operation.id) or item.operation
        fresh = _classify(operation, root)
        if not fresh.ready:
            skipped += 1
            blocked_count += 1
            messages.append(f"Skipped {Path(operation.source_path or '').name}: {fresh.reason}")
            continue
        outcome = _apply_resume_item(
            fresh, root, history, cancel_event=cancel_event, verify_content_hash=verify_content_hash
        )
        messages.extend(outcome.messages)
        if outcome.kind == "moved":
            moved += 1
        elif outcome.kind == "completed":
            completed_links += 1
        elif outcome.kind == "reconciled":
            reconciled += 1
        elif outcome.kind == "failed":
            failed += 1
        else:
            skipped += 1
            blocked_count += 1
        if outcome.cancelledNow:
            cancelled = True

    result = ResumeResult(
        batch_id=batch_id,
        moved=moved,
        completed_links=completed_links,
        reconciled=reconciled,
        failed=failed,
        skipped=skipped,
        messages=tuple(messages),
        cancelled=cancelled,
    )
    _record_resume_status(batch_id, history, result, blocked_count)
    logger.info(
        "Resume of batch %s: %d moved, %d link(s) completed, %d reconciled, %d failed, %d skipped",
        batch_id,
        moved,
        completed_links,
        reconciled,
        failed,
        skipped,
    )
    return result


@dataclass
class _ItemOutcome:
    kind: str  # moved / completed / reconciled / failed / skipped
    messages: tuple[str, ...] = ()
    cancelledNow: bool = False


def _apply_resume_item(
    item: ResumeItem,
    root: Path,
    history: HistoryRepository,
    *,
    cancel_event: threading.Event | None,
    verify_content_hash: bool,
) -> _ItemOutcome:
    operation = item.operation
    source = Path(operation.source_path or "")
    destination = Path(operation.destination_path or "")
    name = source.name or destination.name

    if item.action == ACTION_RECONCILE:
        # The move already happened; only the record is wrong. Correcting the
        # record touches no user file.
        return _mark_success(
            operation, history, name, kind="reconciled", hash_verified=operation.content_sha256 is not None
        )

    if item.action == ACTION_COMPLETE_LINK:
        return _complete_link(operation, source, destination, history)

    # ACTION_MOVE
    parent_reason = _ensure_destination_parent(destination, root)
    if parent_reason is not None:
        _mark_failed(operation, history, parent_reason)
        return _ItemOutcome("failed", (f"Could not resume {name}: {parent_reason}",))

    # Journal intent before acting, exactly like a fresh organize run: if the
    # process dies here, the operation is pending/interrupted again and the
    # next resume assesses the same safe options.
    try:
        history.update_operation(operation.id, STATUS_PENDING, error=None)
    except Exception:
        logger.exception("Could not journal resume intent for operation %s", operation.id)
        return _ItemOutcome("failed", (f"Could not record the resume of {name}; it was not moved",))

    # Content check immediately before the move: a recorded hash is always
    # checked; explicit verification also hashes (and records) here.
    before_digest: str | None = None
    if operation.content_sha256 is not None or verify_content_hash:
        try:
            before_digest = sha256_of_file(
                source,
                expected_size=operation.size_bytes,
                expected_modified_ns=operation.modified_ns,
                expected_file_id=operation.file_id,
                cancel_event=cancel_event,
            )
        except HashCancelledError:
            _mark_interrupted(operation, history, "Resume cancelled before this file was moved")
            return _ItemOutcome("skipped", (f"Skipped {name}: cancelled before hashing finished",), True)
        except (HashVerificationError, OSError) as exc:
            detail = str(exc) if isinstance(exc, HashVerificationError) else describe_os_error(exc)
            reason = f"Content could not be verified before resuming; not moved: {detail}"
            _mark_failed(operation, history, reason)
            return _ItemOutcome("failed", (f"Could not resume {name}: {reason}",))
        if operation.content_sha256 is not None and before_digest != operation.content_sha256:
            reason = "Content does not match the hash recorded for this move; not moved"
            _mark_failed(operation, history, reason)
            return _ItemOutcome("failed", (f"Could not resume {name}: {reason}",))

    from smart_file_organizer.core.fileops import MoveRollbackError, SourceChangedError, move_no_overwrite

    try:
        move_no_overwrite(source, destination, expected_identity=operation.file_id)
    except SourceChangedError as exc:
        reason = str(exc.strerror)
        _mark_skipped(operation, history, reason)
        return _ItemOutcome("skipped", (f"Skipped {name}: {reason}",))
    except FileExistsError:
        reason = "Destination is occupied; not overwritten"
        _mark_skipped(operation, history, reason)
        return _ItemOutcome("skipped", (f"Skipped {name}: {reason}",))
    except OSError as exc:
        reason = f"Move failed: {describe_os_error(exc)}"
        if isinstance(exc, MoveRollbackError):
            reason = f"{reason}. {exc.recovery}"
        _mark_failed(operation, history, reason)
        return _ItemOutcome("failed", (f"Could not resume {name}: {reason}",))

    # Post-move content check whenever we hashed before the move.
    if before_digest is not None:
        try:
            after_digest = sha256_of_file(
                destination,
                expected_size=operation.size_bytes,
                expected_modified_ns=operation.modified_ns,
                expected_file_id=operation.file_id,
                cancel_event=cancel_event,
            )
        except HashCancelledError:
            reason = (
                f"Resumed move finished, but destination content was not verified because hashing was "
                f"cancelled; check '{destination}' manually"
            )
            _mark_failed(operation, history, reason)
            return _ItemOutcome("failed", (f"Moved {name}, but {reason}",), True)
        except (HashVerificationError, OSError) as exc:
            detail = str(exc) if isinstance(exc, HashVerificationError) else describe_os_error(exc)
            reason = f"Resumed move finished, but destination content could not be verified ({detail})"
            _mark_failed(operation, history, reason)
            return _ItemOutcome("failed", (f"Moved {name}, but {reason}",))
        if after_digest != before_digest:
            reason = "Destination content does not match the hash taken before resuming; file left at destination"
            _mark_failed(operation, history, reason)
            return _ItemOutcome("failed", (f"Moved {name}, but {reason}",))

    outcome = _mark_success(
        operation,
        history,
        name,
        kind="moved",
        content_sha256=before_digest,
        hash_verified=before_digest is not None,
        destination=str(destination),
    )
    return outcome


def _complete_link(
    operation: OperationRecord,
    source: Path,
    destination: Path,
    history: HistoryRepository,
) -> _ItemOutcome:
    """Finish a move interrupted between creating the link and removing the source.

    Both names were verified moments ago (in ``_classify``) to be the same
    storage object matching the record. They are verified once more here,
    immediately before the only destructive step: removing the original
    name. The destination name is never removed by this path.
    """
    name = source.name
    reason = _still_same_file(source, destination, operation)
    if reason is not None:
        _mark_failed(operation, history, reason)
        return _ItemOutcome("failed", (f"Could not finish {name}: {reason}",))
    try:
        history.update_operation(operation.id, STATUS_PENDING, error=None)
    except Exception:
        logger.exception("Could not journal resume intent for operation %s", operation.id)
        return _ItemOutcome("failed", (f"Could not record the resume of {name}; nothing was changed",))
    # Final re-verification after journalling, immediately before unlinking.
    reason = _still_same_file(source, destination, operation)
    if reason is not None:
        _mark_failed(operation, history, reason)
        return _ItemOutcome("failed", (f"Could not finish {name}: {reason}",))
    try:
        os.unlink(source)
    except OSError as exc:
        reason = (
            f"The original name could not be removed ({describe_os_error(exc)}); "
            f"the file is still at both '{source}' and '{destination}'"
        )
        _mark_failed(operation, history, reason)
        return _ItemOutcome("failed", (f"Could not finish {name}: {reason}",))
    return _mark_success(
        operation,
        history,
        name,
        kind="completed",
        hash_verified=operation.content_sha256 is not None,
        destination=str(destination),
    )


def _still_same_file(source: Path, destination: Path, operation: OperationRecord) -> str | None:
    try:
        source_stats = os.lstat(source)
        destination_stats = os.lstat(destination)
    except OSError as exc:
        return f"Cannot verify the file at both locations ({describe_os_error(exc)}); nothing was changed"
    if not stat.S_ISREG(source_stats.st_mode) or not stat.S_ISREG(destination_stats.st_mode):
        return "A location no longer holds a regular file; nothing was changed"
    if not source_stats.st_ino or (source_stats.st_dev, source_stats.st_ino) != (
        destination_stats.st_dev,
        destination_stats.st_ino,
    ):
        return "The two locations no longer refer to the same file; nothing was changed"
    return _matches_recorded(source_stats, source, operation)


def _mark_success(
    operation: OperationRecord,
    history: HistoryRepository,
    name: str,
    *,
    kind: str,
    content_sha256: str | None = None,
    hash_verified: bool = False,
    destination: str | None = None,
) -> _ItemOutcome:
    try:
        history.update_operation(
            operation.id,
            STATUS_SUCCESS,
            destination=destination,
            error=None,
            content_sha256=content_sha256,
            hash_verified=True if hash_verified else None,
        )
    except Exception:
        logger.exception("Resumed %s but could not record the outcome", name)
        return _ItemOutcome(
            kind,
            (f"Resumed {name}, but recording it failed; restart the app and check Recovery guidance",),
        )
    return _ItemOutcome(kind)


def _mark_failed(operation: OperationRecord, history: HistoryRepository, reason: str) -> None:
    try:
        history.update_operation(operation.id, STATUS_FAILED, error=reason)
    except Exception:
        logger.exception("Could not record the failed resume of operation %s", operation.id)


def _mark_skipped(operation: OperationRecord, history: HistoryRepository, reason: str) -> None:
    try:
        history.update_operation(operation.id, STATUS_SKIPPED, error=reason)
    except Exception:
        logger.exception("Could not record the skipped resume of operation %s", operation.id)


def _mark_interrupted(operation: OperationRecord, history: HistoryRepository, reason: str) -> None:
    try:
        history.update_operation(operation.id, STATUS_INTERRUPTED, error=reason)
    except Exception:
        logger.exception("Could not record the interrupted resume of operation %s", operation.id)


def _record_resume_status(batch_id: str, history: HistoryRepository, result: ResumeResult, blocked_count: int) -> None:
    if result.cancelled:
        status = "cancelled"
        note = f"Resume cancelled: {result.resolved} file(s) resolved before the stop; run Resume again to continue"
    elif result.failed or blocked_count:
        status = "partial"
        note = (
            f"Resume resolved {result.resolved} file(s); {result.failed} failed, "
            f"{result.skipped} skipped. See Recovery guidance for what remains."
        )
    elif result.resolved:
        status = "completed"
        note = f"Resume finished the batch: {result.resolved} file(s) resolved"
    else:
        status = "partial"
        note = "Resume changed nothing; see Recovery guidance for what remains"
    try:
        history.set_batch_status(batch_id, status, note)
    except Exception:
        logger.exception("Could not record the resume status for batch %s", batch_id)


def _fresh_operation(history: HistoryRepository, batch_id: str, operation_id: int) -> OperationRecord | None:
    for operation in history.list_operations(batch_id):
        if operation.id == operation_id:
            return operation
    return None


def _classify(operation: OperationRecord, root: Path) -> ResumeItem:
    def blocked(reason: str) -> ResumeItem:
        return ResumeItem(operation, None, RESUME_STATUS_BLOCKED, reason)

    def ready(action: str, reason: str = "") -> ResumeItem:
        return ResumeItem(operation, action, RESUME_STATUS_READY, reason)

    if not operation.source_path or not operation.destination_path:
        return blocked("History record is incomplete (no original or no new location)")
    source = Path(operation.source_path)
    destination = Path(operation.destination_path)
    if not is_within(source, root) or not is_within(destination, root):
        return blocked("A recorded path is outside the batch folder")

    parent_reason = _destination_parent_reason(destination, root)
    if parent_reason is not None:
        return blocked(parent_reason)

    at_source = os.path.lexists(source)
    at_destination = os.path.lexists(destination)
    if not at_source and not at_destination:
        return blocked("The file is at neither recorded location")
    if at_source and at_destination:
        return _classify_both(operation, source, destination)
    if at_source:
        return _classify_source_only(operation, source)
    return _classify_destination_only(operation, destination)


def _classify_both(operation: OperationRecord, source: Path, destination: Path) -> ResumeItem:
    def blocked(reason: str) -> ResumeItem:
        return ResumeItem(operation, None, RESUME_STATUS_BLOCKED, reason)

    try:
        source_stats = os.lstat(source)
        destination_stats = os.lstat(destination)
    except OSError as exc:
        return blocked(f"Cannot verify the file at both locations: {describe_os_error(exc)}")
    if not stat.S_ISREG(source_stats.st_mode) or not stat.S_ISREG(destination_stats.st_mode):
        return blocked("A location no longer holds a regular file")
    same_object = bool(source_stats.st_ino) and (source_stats.st_dev, source_stats.st_ino) == (
        destination_stats.st_dev,
        destination_stats.st_ino,
    )
    if not same_object:
        return blocked("The file is at both locations as two different files; neither copy will be touched")
    mismatch = _matches_recorded(source_stats, source, operation)
    if mismatch is not None:
        return blocked(mismatch)
    hash_reason = _recorded_hash_reason(destination, operation)
    if hash_reason is not None:
        return blocked(hash_reason)
    return ResumeItem(
        operation,
        ACTION_COMPLETE_LINK,
        RESUME_STATUS_READY,
        "Interrupted after the destination was created; resuming removes only the original name",
    )


def _classify_source_only(operation: OperationRecord, source: Path) -> ResumeItem:
    def blocked(reason: str) -> ResumeItem:
        return ResumeItem(operation, None, RESUME_STATUS_BLOCKED, reason)

    try:
        stats = os.lstat(source)
    except OSError as exc:
        return blocked(f"Cannot verify the file at its original location: {describe_os_error(exc)}")
    if not stat.S_ISREG(stats.st_mode):
        return blocked("The original location is no longer a regular file (link or special file)")
    mismatch = _matches_recorded(stats, source, operation)
    if mismatch is not None:
        return blocked(mismatch)
    hash_reason = _recorded_hash_reason(source, operation)
    if hash_reason is not None:
        return blocked(hash_reason)
    return ResumeItem(operation, ACTION_MOVE, RESUME_STATUS_READY)


def _classify_destination_only(operation: OperationRecord, destination: Path) -> ResumeItem:
    def blocked(reason: str) -> ResumeItem:
        return ResumeItem(operation, None, RESUME_STATUS_BLOCKED, reason)

    try:
        stats = os.lstat(destination)
    except OSError as exc:
        return blocked(f"Cannot verify the file at its new location: {describe_os_error(exc)}")
    if not stat.S_ISREG(stats.st_mode):
        return blocked("The new location is no longer a regular file (link or special file)")
    mismatch = _matches_recorded(stats, destination, operation)
    if mismatch is not None:
        return blocked(mismatch)
    hash_reason = _recorded_hash_reason(destination, operation)
    if hash_reason is not None:
        return blocked(hash_reason)
    return ResumeItem(
        operation,
        ACTION_RECONCILE,
        RESUME_STATUS_READY,
        "The move finished but was not recorded; resuming only corrects the record",
    )


def _matches_recorded(stats: os.stat_result, path: Path, operation: OperationRecord) -> str | None:
    """None when ``stats`` still matches the history record, else why not."""
    if operation.size_bytes is not None and stats.st_size != operation.size_bytes:
        return "The file changed size since it was recorded"
    if operation.modified_ns is not None and stats.st_mtime_ns != operation.modified_ns:
        return "The file changed since it was recorded"
    if operation.file_id is not None and file_identity(stats, path) != operation.file_id:
        return "The location now holds a different file than the one recorded"
    return None


def _recorded_hash_reason(path: Path, operation: OperationRecord) -> str | None:
    """None when there is no recorded hash or the file matches it, else why not."""
    expected = operation.content_sha256
    if expected is None:
        return None
    try:
        digest = sha256_of_file(
            path,
            expected_size=operation.size_bytes,
            expected_modified_ns=operation.modified_ns,
            expected_file_id=operation.file_id,
        )
    except HashVerificationError as exc:
        return f"The file could not be verified against its recorded hash: {exc}"
    except OSError as exc:
        return f"The file could not be verified against its recorded hash: {describe_os_error(exc)}"
    if digest != expected:
        return "The file content does not match the hash recorded for this move"
    return None


def _destination_parent_reason(destination: Path, root: Path) -> str | None:
    """Refuse (without creating anything) when the destination folder is unsafe."""
    parent = destination.parent
    if os.path.lexists(parent):
        if is_link_like(parent) or not parent.is_dir():
            return "The destination folder is blocked by a file or link"
        if not is_within(parent, root):
            return "The destination folder resolves outside the selected folder"
        return None
    # Walk up to the nearest existing ancestor and apply the same checks.
    ancestor = parent
    while not os.path.lexists(ancestor):
        if ancestor == ancestor.parent:
            break
        ancestor = ancestor.parent
    if is_link_like(ancestor) or not ancestor.is_dir():
        return "The destination folder can only be reached through a file or link"
    if not is_within(ancestor, root):
        return "The destination folder resolves outside the selected folder"
    return None


def _ensure_destination_parent(destination: Path, root: Path) -> str | None:
    """Create a missing destination folder inside the root, or explain why not."""
    reason = _destination_parent_reason(destination, root)
    if reason is not None:
        return reason
    parent = destination.parent
    if os.path.lexists(parent):
        return None
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return f"Could not create the destination folder: {describe_os_error(exc)}"
    # Re-verify after creation: a swapped-in link must not redirect the move.
    if is_link_like(parent) or not parent.is_dir():
        return "The destination folder is no longer a plain folder"
    if not is_within(parent, root):
        return "The destination folder resolves outside the selected folder"
    return None
