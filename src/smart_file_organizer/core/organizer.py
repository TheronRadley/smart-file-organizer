"""Organization planning and guarded execution. Independent of the user interface.

Workflow:

1. :func:`build_plan` turns a :class:`ScanResult` into proposed moves, skipping
   anything unsafe or ambiguous and reserving destination names so that files
   in the same batch never collide with each other.
2. :func:`execute_plan` re-validates every selected operation immediately
   before touching the filesystem (source identity, size and timestamp,
   destination containment, collisions), records it in history, and moves it
   with :func:`~smart_file_organizer.core.fileops.move_no_overwrite`.

Each file is moved individually. The filesystem cannot provide a multi-file
transaction, so a batch can end partially applied; every outcome is recorded
and the batch status reports ``partial`` in that case.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
from collections.abc import Callable, Collection, Iterable
from datetime import datetime
from pathlib import Path

from smart_file_organizer.config import (
    COLLISION_RENAME,
    COLLISION_SKIP,
    COLLISION_STRATEGIES,
    ORGANIZE_BY_DATE,
    ORGANIZE_BY_EXTENSION,
    ORGANIZE_BY_TYPE,
    ORGANIZE_MODES,
)
from smart_file_organizer.core.classifier import Classifier
from smart_file_organizer.core.fileops import MoveRollbackError, SourceChangedError, move_no_overwrite
from smart_file_organizer.core.hashing import HashCancelledError, HashVerificationError, sha256_of_file
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import (
    BATCH_ORGANIZE,
    OP_CREATE_FOLDER,
    OP_MOVE,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_READY,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    STATUS_WOULD_MOVE,
    BatchOutcome,
    FileEntry,
    OperationOutcome,
    OrganizePlan,
    PlannedOperation,
    ScanResult,
)
from smart_file_organizer.core.operation_guard import operation_lock
from smart_file_organizer.core.scanner import describe_os_error, file_identity
from smart_file_organizer.utils.paths import (
    is_link_like,
    is_within,
    sanitize_name,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int], None]
DATE_FOLDER_FORMAT = "%Y-%m"
NO_EXTENSION_FOLDER = "No Extension"
MAX_COLLISION_NUMBER = 10_000
CANCELLED_REASON = "Cancelled before this file was processed"


def destination_folder_for(entry: FileEntry, organize_by: str, classifier: Classifier) -> str:
    """Return the destination folder name (relative to the root) for ``entry``."""
    if organize_by == ORGANIZE_BY_TYPE:
        return classifier.folder_for_category(entry.category)
    if organize_by == ORGANIZE_BY_EXTENSION:
        return sanitize_name(entry.extension.upper()) if entry.extension else NO_EXTENSION_FOLDER
    if organize_by == ORGANIZE_BY_DATE:
        return datetime.fromtimestamp(entry.modified_ns / 1_000_000_000).strftime(DATE_FOLDER_FORMAT)
    raise ValueError(f"Unknown organize mode: {organize_by}")


def build_plan(
    scan: ScanResult,
    classifier: Classifier,
    *,
    organize_by: str = ORGANIZE_BY_TYPE,
    collision_strategy: str = COLLISION_RENAME,
    disabled_categories: Collection[str] = (),
) -> OrganizePlan:
    """Propose a move for every file in ``scan`` without touching the filesystem."""
    if organize_by not in ORGANIZE_MODES:
        raise ValueError(f"Unknown organize mode: {organize_by}")
    if collision_strategy not in COLLISION_STRATEGIES:
        raise ValueError(f"Unknown collision strategy: {collision_strategy}")

    disabled = set(disabled_categories)
    folders = [destination_folder_for(entry, organize_by, classifier) for entry in scan.entries]
    # Files already inside any folder this tool manages are never organized again.
    protected = classifier.managed_folder_names() | {folder.casefold() for folder in folders}

    reserved: set[str] = set()
    next_suffix: dict[str, int] = {}
    blocked_folders: dict[str, bool] = {}  # folder name -> True when a file or link is in the way
    operations: list[PlannedOperation] = []
    for index, (entry, folder) in enumerate(zip(scan.entries, folders, strict=True)):
        operations.append(
            _plan_entry(
                index,
                entry,
                folder,
                scan.root,
                collision_strategy=collision_strategy,
                protected=protected,
                reserved=reserved,
                skip_categories=disabled if organize_by == ORGANIZE_BY_TYPE else set(),
                blocked_folders=blocked_folders,
                next_suffix=next_suffix,
            )
        )
    return OrganizePlan(
        root=scan.root,
        organize_by=organize_by,
        collision_strategy=collision_strategy,
        operations=tuple(operations),
    )


def _plan_entry(
    index: int,
    entry: FileEntry,
    folder: str,
    root: Path,
    *,
    collision_strategy: str,
    protected: set[str],
    reserved: set[str],
    skip_categories: set[str],
    blocked_folders: dict[str, bool],
    next_suffix: dict[str, int],
) -> PlannedOperation:
    def skipped(reason: str) -> PlannedOperation:
        return _operation(index, entry, folder="", destination=None, status=STATUS_SKIPPED, reason=reason)

    if entry.category in skip_categories:
        return skipped(f"The '{entry.category}' category is turned off in Settings")
    if entry.top_folder is not None and entry.top_folder.casefold() in protected:
        return skipped(f"Already inside the '{entry.top_folder}' folder; organized folders are not re-sorted")

    destination_dir = root / folder
    if folder not in blocked_folders:
        blocked_folders[folder] = is_link_like(destination_dir) or (
            os.path.lexists(destination_dir) and not destination_dir.is_dir()
        )
    if blocked_folders[folder]:
        return skipped(f"A file or link named '{folder}' is in the way of the destination folder")
    if _key(entry.path.parent) == _key(destination_dir):
        return skipped("Already in its destination folder")

    chosen = _choose_destination(destination_dir / entry.name, reserved, collision_strategy, next_suffix)
    if chosen is None:
        return skipped(f"A file named '{entry.name}' already exists in '{folder}' (collision strategy: skip)")
    reserved.add(_key(chosen))
    return _operation(index, entry, folder=folder, destination=chosen, status=STATUS_READY, reason="")


def _operation(
    index: int,
    entry: FileEntry,
    *,
    folder: str,
    destination: Path | None,
    status: str,
    reason: str,
) -> PlannedOperation:
    return PlannedOperation(
        index=index,
        source=entry.path,
        source_relative=entry.relative_path,
        size=entry.size,
        modified_ns=entry.modified_ns,
        file_id=entry.file_id,
        category=entry.category,
        destination_folder=folder,
        destination=destination,
        status=status,
        reason=reason,
    )


def _choose_destination(
    target: Path,
    reserved: set[str],
    strategy: str,
    next_suffix: dict[str, int],
) -> Path | None:
    """Return a free destination for ``target`` or None when the strategy forbids renaming.

    ``next_suffix`` remembers where the numbering for each base name stopped, so many files
    with the same name are numbered in linear rather than quadratic time.
    """
    if _is_free(target, reserved):
        return target
    if strategy == COLLISION_SKIP:
        return None
    base = _key(target)
    for number in range(next_suffix.get(base, 2), MAX_COLLISION_NUMBER):
        candidate = target.with_name(f"{target.stem} ({number}){target.suffix}")
        if _is_free(candidate, reserved):
            next_suffix[base] = number + 1
            return candidate
    return None


def _is_free(path: Path, reserved: set[str]) -> bool:
    return _key(path) not in reserved and not os.path.lexists(path)


def _key(path: Path) -> str:
    """Cheap comparison key for planning. Symlinks are not resolved here; execution re-checks them."""
    return os.path.normcase(os.path.abspath(path))


def check_source(operation: PlannedOperation, root: Path) -> str | None:
    """Re-validate a planned source against the filesystem. Returns a refusal reason or None.

    Read-only; used both for dry runs and immediately before each real move.
    """
    if not is_within(operation.source, root):
        return "Source is outside the selected folder"
    try:
        stats = os.lstat(operation.source)
    except FileNotFoundError:
        return "Source no longer exists"
    except OSError as exc:
        return f"Source cannot be read: {describe_os_error(exc)}"
    if not _is_regular(stats.st_mode):
        return "Source is not a regular file (link or special file)"
    if stats.st_size != operation.size or stats.st_mtime_ns != operation.modified_ns:
        return "Source changed after the preview was built; rescan before organizing"
    if operation.file_id is not None and file_identity(stats, operation.source) != operation.file_id:
        return "Source was replaced by a different file after the preview was built"
    return None


def _is_regular(mode: int) -> bool:
    return stat.S_ISREG(mode)


def execute_plan(
    plan: OrganizePlan,
    *,
    history: HistoryRepository | None,
    selected: Iterable[int] | None = None,
    dry_run: bool = False,
    cancel_event: threading.Event | None = None,
    progress: ProgressCallback | None = None,
    kind: str = BATCH_ORGANIZE,
    verify_content_hash: bool = False,
) -> BatchOutcome:
    """Apply (or dry-run) the selected operations of ``plan``.

    ``selected`` holds operation indices; None means every operation. Dry runs
    perform the same validation but never create folders, move files or write history.

    With ``verify_content_hash``, each file is SHA-256 hashed before it moves
    (the digest is recorded in history) and hashed again at the destination;
    a mismatch is reported as a failure and left for inspection, never hidden.
    """
    if not dry_run and history is None:
        raise ValueError("A history repository is required when changes are applied")
    chosen_indices = None if selected is None else set(selected)
    operations = [op for op in plan.operations if chosen_indices is None or op.index in chosen_indices]

    if dry_run:
        return _execute_plan(
            plan,
            operations,
            history=history,
            dry_run=True,
            cancel_event=cancel_event,
            progress=progress,
            kind=kind,
            verify_content_hash=verify_content_hash,
        )

    with operation_lock(plan.root) as acquired:
        if not acquired:
            # Another organize/undo/watch operation is moving files in this
            # folder right now. Acting on this preview could mean acting on a
            # half-moved tree, so every selected operation is refused.
            reason = "Another file operation is already running for this folder; nothing was moved"
            outcome = BatchOutcome(root=plan.root, dry_run=False, batch_id=None)
            outcome.outcomes.extend(
                OperationOutcome(
                    op.index,
                    str(op.source),
                    str(op.destination) if op.destination else None,
                    STATUS_SKIPPED,
                    reason,
                    op.size,
                )
                for op in operations
            )
            return outcome
        return _execute_plan(
            plan,
            operations,
            history=history,
            dry_run=False,
            cancel_event=cancel_event,
            progress=progress,
            kind=kind,
            verify_content_hash=verify_content_hash,
        )


def _execute_plan(
    plan: OrganizePlan,
    operations: list[PlannedOperation],
    *,
    history: HistoryRepository | None,
    dry_run: bool,
    cancel_event: threading.Event | None,
    progress: ProgressCallback | None,
    kind: str,
    verify_content_hash: bool = False,
) -> BatchOutcome:
    batch_id: str | None = None
    if not dry_run and operations and history is not None:
        batch_id = history.create_batch(kind, plan.root)
    outcome = BatchOutcome(root=plan.root, dry_run=dry_run, batch_id=batch_id)

    total = len(operations)
    for position, operation in enumerate(operations, start=1):
        if cancel_event is not None and cancel_event.is_set():
            outcome.cancelled = True
            for remaining in operations[position - 1 :]:
                outcome.outcomes.append(_record_skip(remaining, CANCELLED_REASON, history, batch_id))
            break
        outcome.outcomes.append(
            _apply_operation(operation, plan, dry_run, history, batch_id, cancel_event, verify_content_hash)
        )
        if progress is not None:
            progress(position, total)

    if batch_id is not None and history is not None:
        try:
            history.finish_batch(batch_id, _batch_status(outcome), _summary(outcome))
        except Exception:
            # The moves already happened; losing the batch-finalize write must
            # not erase the per-operation outcomes the caller is about to show.
            # Operations still marked pending are reconciled as interrupted on
            # the next start, so every completed move stays discoverable.
            logger.exception("Could not finalize batch %s in history; outcomes are still reported", batch_id)
    return outcome


def _batch_status(outcome: BatchOutcome) -> str:
    if outcome.cancelled:
        return "cancelled"
    if outcome.failed_count:
        return "partial"
    return "completed"


def _summary(outcome: BatchOutcome) -> str:
    return f"{outcome.success_count} moved, {outcome.skipped_count} skipped, {outcome.failed_count} failed"


def _record_skip(
    operation: PlannedOperation,
    reason: str,
    history: HistoryRepository | None,
    batch_id: str | None,
) -> OperationOutcome:
    destination = str(operation.destination) if operation.destination else None
    if history is not None and batch_id is not None:
        history.record_operation(
            batch_id,
            OP_MOVE,
            source=str(operation.source),
            destination=destination,
            size=operation.size,
            modified_ns=operation.modified_ns,
            file_id=operation.file_id,
            status=STATUS_SKIPPED,
            error=reason,
        )
    return OperationOutcome(operation.index, str(operation.source), destination, STATUS_SKIPPED, reason, operation.size)


def _apply_operation(
    operation: PlannedOperation,
    plan: OrganizePlan,
    dry_run: bool,
    history: HistoryRepository | None,
    batch_id: str | None,
    cancel_event: threading.Event | None = None,
    verify_content_hash: bool = False,
) -> OperationOutcome:
    if operation.status != STATUS_READY or operation.destination is None:
        return _record_skip(operation, operation.reason or "Not eligible", history, batch_id)

    refusal = check_source(operation, plan.root)
    if refusal is not None:
        return _record_skip(operation, refusal, history, batch_id)

    destination_dir = plan.root / operation.destination_folder
    refusal = _check_destination_folder(destination_dir, plan.root)
    if refusal is not None:
        return _record_skip(operation, refusal, history, batch_id)

    target = operation.destination
    if os.path.lexists(target):
        if plan.collision_strategy == COLLISION_SKIP:
            return _record_skip(operation, "Destination appeared after the preview; skipped", history, batch_id)
        target = _next_free_name(target)
    if not is_within(target, plan.root):
        return _record_skip(operation, "Destination resolves outside the selected folder", history, batch_id)

    if dry_run:
        return OperationOutcome(
            operation.index, str(operation.source), str(target), STATUS_WOULD_MOVE, "", operation.size
        )

    assert history is not None and batch_id is not None
    if not destination_dir.exists():
        try:
            os.mkdir(destination_dir)
        except FileExistsError:
            pass  # created concurrently; re-validated below
        except OSError as exc:
            return _record_skip(operation, f"Could not create folder: {describe_os_error(exc)}", history, batch_id)
        else:
            history.record_operation(
                batch_id,
                OP_CREATE_FOLDER,
                source=None,
                destination=str(destination_dir),
                status=STATUS_SUCCESS,
            )
    if not destination_dir.is_dir() or is_link_like(destination_dir):
        return _record_skip(operation, "Destination folder is no longer a plain folder", history, batch_id)

    # Final re-validation: creating the destination folder can take arbitrarily
    # long, so the source is checked again immediately before it is moved.
    refusal = check_source(operation, plan.root)
    if refusal is not None:
        return _record_skip(operation, refusal, history, batch_id)

    # Optional content verification: hash the validated source now. If the
    # file cannot be hashed (changed, unreadable, cancelled) it is not moved,
    # because a move we cannot verify is exactly what this setting prevents.
    source_digest: str | None = None
    if verify_content_hash:
        try:
            source_digest = sha256_of_file(
                operation.source,
                expected_size=operation.size,
                expected_modified_ns=operation.modified_ns,
                expected_file_id=operation.file_id,
                cancel_event=cancel_event,
            )
        except HashCancelledError:
            return _record_skip(operation, CANCELLED_REASON, history, batch_id)
        except HashVerificationError as exc:
            return _record_skip(
                operation, f"Content could not be hashed for verification; not moved: {exc}", history, batch_id
            )
        except OSError as exc:
            return _record_skip(
                operation,
                f"Content could not be hashed for verification; not moved: {describe_os_error(exc)}",
                history,
                batch_id,
            )

    operation_id = history.record_operation(
        batch_id,
        OP_MOVE,
        source=str(operation.source),
        destination=str(target),
        size=operation.size,
        modified_ns=operation.modified_ns,
        file_id=operation.file_id,
        status=STATUS_PENDING,
        content_sha256=source_digest,
    )

    # Last-moment containment re-check: the destination folder could have been
    # swapped for a symlink/junction after every earlier check (including while
    # the operation above was being journaled). If containment can no longer
    # be guaranteed, fail closed and do not call the move at all.
    refusal = _check_destination_folder(destination_dir, plan.root)
    if refusal is None and not is_within(target, plan.root):
        refusal = "Destination resolves outside the selected folder"
    if refusal is not None:
        history.update_operation(operation_id, STATUS_SKIPPED, error=refusal)
        return OperationOutcome(
            operation.index, str(operation.source), str(target), STATUS_SKIPPED, refusal, operation.size
        )

    try:
        move_no_overwrite(operation.source, target, expected_identity=operation.file_id)
    except SourceChangedError as exc:
        # The path was swapped between the check and the move: report, do not follow it.
        reason = str(exc.strerror)
        history.update_operation(operation_id, STATUS_SKIPPED, error=reason)
        return OperationOutcome(
            operation.index, str(operation.source), str(target), STATUS_SKIPPED, reason, operation.size
        )
    except FileExistsError:
        reason = "Destination was created by another program during the batch; skipped"
        history.update_operation(operation_id, STATUS_SKIPPED, error=reason)
        return OperationOutcome(
            operation.index, str(operation.source), str(target), STATUS_SKIPPED, reason, operation.size
        )
    except OSError as exc:
        reason = f"Move failed: {describe_os_error(exc)}"
        if isinstance(exc, MoveRollbackError):
            # Nothing was lost, but an extra copy was kept: say so, and how to resolve it.
            reason = f"{reason}. {exc.recovery}"
        history.update_operation(operation_id, STATUS_FAILED, error=reason)
        logger.warning("Move of %s failed: %s", operation.source.name, exc)
        return OperationOutcome(
            operation.index, str(operation.source), str(target), STATUS_FAILED, reason, operation.size
        )

    # Optional verification, second half: hash the file at its new location
    # and compare with the digest recorded before the move. A mismatch (or a
    # file that can no longer be read) is a failure the user must see: the
    # file stays where it is, nothing is renamed back automatically, and
    # undo/resume will refuse the file until a person has checked it.
    hash_verified = False
    if verify_content_hash and source_digest is not None:
        try:
            destination_digest = sha256_of_file(
                target,
                expected_size=operation.size,
                expected_modified_ns=operation.modified_ns,
                expected_file_id=operation.file_id,
                cancel_event=cancel_event,
            )
        except HashCancelledError:
            reason = (
                "Moved, but the destination content was not verified because hashing was cancelled; "
                f"check the file at '{target}' manually before undoing"
            )
            history.update_operation(operation_id, STATUS_FAILED, error=reason)
            return OperationOutcome(
                operation.index, str(operation.source), str(target), STATUS_FAILED, reason, operation.size
            )
        except (HashVerificationError, OSError) as exc:
            detail = str(exc) if isinstance(exc, HashVerificationError) else describe_os_error(exc)
            reason = (
                f"Moved, but the destination content could not be verified ({detail}); "
                f"the file was left at '{target}'. Check it before undoing or resuming."
            )
            history.update_operation(operation_id, STATUS_FAILED, error=reason)
            return OperationOutcome(
                operation.index, str(operation.source), str(target), STATUS_FAILED, reason, operation.size
            )
        if destination_digest != source_digest:
            reason = (
                "Destination content does not match the hash recorded before the move; "
                f"the file was left at '{target}'. Check it before undoing or resuming."
            )
            history.update_operation(operation_id, STATUS_FAILED, error=reason)
            return OperationOutcome(
                operation.index, str(operation.source), str(target), STATUS_FAILED, reason, operation.size
            )
        hash_verified = True

    try:
        history.update_operation(
            operation_id, STATUS_SUCCESS, destination=str(target), hash_verified=hash_verified or None
        )
    except Exception:
        # The file is already moved. The operation stays 'pending' in history,
        # so on the next start it is marked interrupted and Recovery guidance
        # will locate the file at its destination: the completed move remains
        # discoverable instead of vanishing with the failed write.
        logger.exception(
            "Move of %s succeeded but recording it failed; it will surface as interrupted on restart",
            operation.source.name,
        )
        return OperationOutcome(
            operation.index,
            str(operation.source),
            str(target),
            STATUS_SUCCESS,
            "Moved, but recording the result in history failed; restart the app and check Recovery guidance",
            operation.size,
        )
    return OperationOutcome(operation.index, str(operation.source), str(target), STATUS_SUCCESS, "", operation.size)


def _check_destination_folder(destination_dir: Path, root: Path) -> str | None:
    if os.path.lexists(destination_dir) and (is_link_like(destination_dir) or not destination_dir.is_dir()):
        return "Destination folder is blocked by a file or link"
    if not is_within(destination_dir, root):
        return "Destination folder resolves outside the selected folder"
    return None


def _next_free_name(target: Path) -> Path:
    for number in range(2, MAX_COLLISION_NUMBER):
        candidate = target.with_name(f"{target.stem} ({number}){target.suffix}")
        if not os.path.lexists(candidate):
            return candidate
    raise FileExistsError(f"No free name available for {target.name}")
