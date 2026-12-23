"""Finish a batch that a crash, a cancellation or a failed move left incomplete.

The journal holds everything needed: the approved moves that never started, and
the attempts whose outcome is missing or failed. Resuming never guesses. Each
file is located on disk first, and then one of four things happens to it:

* ``move`` - it is untouched, so the approved move runs with the usual checks;
* ``record`` - the move did happen but was never recorded, so history is
  corrected, which makes Undo available for it;
* ``close`` - nothing is left to do and the entry is closed with the reason;
* ``manual`` - its whereabouts are uncertain, so it is left exactly as it is.

A batch that was being undone is resumed in that direction: the remaining files
are restored, never moved forward again.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from smart_file_organizer.config import COLLISION_SKIP
from smart_file_organizer.core.boundary import BoundaryError, directory_identity
from smart_file_organizer.core.cancellation import Cancellation
from smart_file_organizer.core.hashing import HashCancelled
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import (
    OP_MOVE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_PENDING,
    STATUS_READY,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    UNDO_DONE,
    UNDO_FAILED,
    UNDO_PENDING,
    BatchRecord,
    OperationRecord,
    OrganizePlan,
    PlannedMove,
    PlannedOperation,
)
from smart_file_organizer.core.operation_guard import operation_lock
from smart_file_organizer.core.organizer import (
    CANCELLED_REASON,
    DESTINATION_CHANGED_REASON,
    JournalSlot,
    ProgressCallback,
    check_source,
    run_operations,
)
from smart_file_organizer.core.recovery import MISSING, VERIFIED, locate
from smart_file_organizer.core.scanner import describe_os_error, file_identity
from smart_file_organizer.core.undo import UndoError, undo_batch_locked
from smart_file_organizer.utils.paths import protected_root_reason

logger = logging.getLogger(__name__)

RESUME_MOVE = "move"
RESUME_RECORD = "record"
RESUME_CLOSE = "close"
RESUME_MANUAL = "manual"

DIRECTION_ORGANIZE = "organize"
DIRECTION_UNDO = "undo"

_UNRESOLVED = (STATUS_PENDING, STATUS_INTERRUPTED, STATUS_FAILED)
Locator = Callable[[str | None, OperationRecord], str]


class ResumeError(ValueError):
    """The batch cannot be resumed (unknown, a dry run, busy, or already finished)."""


@dataclass(frozen=True)
class ResumeItem:
    """What resuming will do with one file, and why."""

    action: str
    source: Path
    destination: Path
    reason: str = ""
    planned: PlannedMove | None = None
    operation: OperationRecord | None = None


@dataclass(frozen=True)
class ResumePreview:
    batch: BatchRecord
    direction: str
    items: tuple[ResumeItem, ...]
    closes_undo: bool = False  # every file is back, but the undo was never finalized

    def with_action(self, action: str) -> tuple[ResumeItem, ...]:
        return tuple(item for item in self.items if item.action == action)

    @property
    def can_resume(self) -> bool:
        return self.closes_undo or any(item.action != RESUME_MANUAL for item in self.items)


@dataclass(frozen=True)
class ResumeResult:
    """``moved`` counts files moved forward, or restored when an undo was resumed."""

    batch_id: str
    direction: str
    moved: int
    recorded: int
    skipped: int
    failed: int
    manual: int
    cancelled: bool = False
    messages: tuple[str, ...] = ()

    @property
    def finished(self) -> bool:
        return not (self.failed or self.manual or self.cancelled)


def preview_resume(
    batch_id: str,
    history: HistoryRepository,
    *,
    verify_content: bool = False,
    cancel_event: Cancellation | None = None,
) -> ResumePreview:
    """Classify every unfinished file of a batch without changing anything."""
    batch = history.get_batch(batch_id)
    if batch is None:
        raise ResumeError("That batch no longer exists in history.")
    if batch.dry_run:
        raise ResumeError("A dry run changes nothing, so there is nothing to resume.")
    root = Path(batch.root_path)
    _require_root(root, batch)
    moves = [op for op in history.list_operations(batch_id) if op.op_type == OP_MOVE]
    undoing = batch.status != "undone" and any(op.undo_status is not None for op in moves)

    def look(path: str | None, operation: OperationRecord) -> str:
        return locate(path or "", batch, operation, verify_content=verify_content, cancel_event=cancel_event)

    items: list[ResumeItem] = []
    for operation in moves:
        if operation.status in _UNRESOLVED:
            items.append(_classify_attempt(operation, root, history, look, undoing=undoing))
        elif undoing and operation.status == STATUS_SUCCESS and operation.undo_status != UNDO_DONE:
            items.append(_classify_restore(operation, look))
    if not undoing:
        items.extend(_classify_planned(planned, root) for planned in history.list_planned(batch_id))
    direction = DIRECTION_UNDO if undoing else DIRECTION_ORGANIZE
    return ResumePreview(batch, direction, tuple(items), closes_undo=undoing and not items)


def _require_root(root: Path, batch: BatchRecord) -> None:
    """Refuse the whole batch when its folder is unavailable.

    With a drive unplugged, every waiting file looks missing; judging them one by
    one would close entries that are perfectly resumable once it is back.
    """
    try:
        if protected := protected_root_reason(root):
            raise BoundaryError(f"it is {protected}", root)
        if batch.root_identity is not None and directory_identity(root) != batch.root_identity:
            raise BoundaryError("it has been replaced or moved", root)
        directory_identity(root)
    except OSError as exc:
        raise ResumeError(
            f"The batch folder '{root}' is not available: {describe_os_error(exc)}. Nothing was changed."
        ) from exc


def _classify_attempt(
    operation: OperationRecord, root: Path, history: HistoryRepository, look: Locator, *, undoing: bool
) -> ResumeItem:
    """A move that failed, or that started without its outcome being recorded."""
    source, destination = Path(operation.source_path or ""), Path(operation.destination_path or "")

    def item(action: str, reason: str = "") -> ResumeItem:
        return ResumeItem(action, source, destination, reason, operation=operation)

    if not operation.source_path or not operation.destination_path:
        return item(RESUME_MANUAL, "History record is incomplete")
    at_source = look(operation.source_path, operation)
    at_destination = look(operation.destination_path, operation)
    refusal = check_source(_operation(0, root, operation), root)
    # Without a file ID nothing can be "verified"; size and timestamp are then all that the
    # first attempt had to go on too, so the same check is enough to retry it.
    untouched = at_source == VERIFIED or (operation.file_id is None and refusal is None)
    if untouched and at_destination != VERIFIED:
        if undoing:
            return item(RESUME_CLOSE, "Never moved; the batch is being undone")
        if os.path.lexists(destination):
            return item(RESUME_CLOSE, DESTINATION_CHANGED_REASON)
        return item(RESUME_MOVE)
    if at_source == MISSING and at_destination == VERIFIED:
        if history.recorded_by_another_operation(operation):
            return item(RESUME_CLOSE, "Moved by a later batch; use that batch to undo it")
        return item(RESUME_RECORD)
    if at_source == at_destination == VERIFIED:
        return item(RESUME_MANUAL, "Both locations hold the recorded file; check them before removing either")
    if at_source == at_destination == MISSING:
        return item(RESUME_MANUAL, "The file is at neither recorded location")
    if at_destination == MISSING and (operation.status == STATUS_FAILED or _same_file(source, operation)):
        # It never left, but it was edited since, so the old approval no longer covers it.
        return item(RESUME_CLOSE, refusal or "Source changed after the preview was built; rescan before organizing")
    return item(RESUME_MANUAL, "The file at the recorded locations could not be verified")


def _same_file(path: Path, operation: OperationRecord) -> bool:
    try:
        return operation.file_id is not None and file_identity(path.lstat(), path) == operation.file_id
    except OSError:
        return False


def _record_as_moved(operation: OperationRecord, history: HistoryRepository) -> None:
    """Record a move found to have happened, with the file's new ID where the move changed it."""
    path = Path(operation.destination_path or "")
    try:
        found = file_identity(path.lstat(), path)
    except OSError:
        found = None  # Gone again since it was located; Undo will say so.
    history.update_operation(operation.id, STATUS_SUCCESS, moved_file_id=found if found != operation.file_id else None)


def _classify_restore(operation: OperationRecord, look: Locator) -> ResumeItem:
    """A recorded move whose undo has not finished."""
    source, destination = Path(operation.source_path or ""), Path(operation.destination_path or "")
    if (
        operation.undo_status in (UNDO_PENDING, UNDO_FAILED)
        and look(operation.source_path, operation) == VERIFIED
        and look(operation.destination_path, operation) == MISSING
    ):
        return ResumeItem(RESUME_RECORD, source, destination, "Already restored", operation=operation)
    return ResumeItem(RESUME_MOVE, source, destination, operation=operation)


def _classify_planned(planned: PlannedMove, root: Path) -> ResumeItem:
    """An approved move that never started. The same checks run again when it does."""
    source, destination = Path(planned.source_path), Path(planned.destination_path)
    reason = check_source(_operation(0, root, planned), root)
    if reason is None and os.path.lexists(destination):
        reason = DESTINATION_CHANGED_REASON
    return ResumeItem(RESUME_CLOSE if reason else RESUME_MOVE, source, destination, reason or "", planned=planned)


def resume_batch(
    batch_id: str,
    history: HistoryRepository,
    *,
    verify_content: bool = False,
    cancel_event: Cancellation | None = None,
    progress: ProgressCallback | None = None,
) -> ResumeResult:
    """Finish an incomplete batch. Uncertain files are reported and left untouched."""
    batch = history.get_batch(batch_id)
    if batch is None:
        raise ResumeError("That batch no longer exists in history.")
    with operation_lock(batch.root_path) as acquired:
        if not acquired:
            raise ResumeError("Another file operation is already running for this folder; nothing was changed.")
        try:
            preview = preview_resume(batch_id, history, verify_content=True, cancel_event=cancel_event)
        except HashCancelled:
            raise ResumeError("Resume was cancelled while checking file contents. Nothing was changed.") from None
        if not preview.items and not preview.closes_undo:
            raise ResumeError("Every file in this batch is accounted for. There is nothing to resume.")
        if preview.direction == DIRECTION_UNDO:
            return _resume_undo(preview, history, cancel_event)
        return _resume_organize(preview, history, verify_content, cancel_event, progress)


def _resume_organize(
    preview: ResumePreview,
    history: HistoryRepository,
    verify_content: bool,
    cancel_event: Cancellation | None,
    progress: ProgressCallback | None,
) -> ResumeResult:
    batch = preview.batch
    recorded = 0
    for item in preview.with_action(RESUME_RECORD):
        assert item.operation is not None
        _record_as_moved(item.operation, history)
        if item.operation.content_hash is not None:
            history.set_content_result(item.operation.id, True)  # Compared while locating the file.
        recorded += 1

    # Planned files that no longer qualify go through the same loop: it re-checks them and
    # records the refusal, exactly as it would have if the batch had reached them.
    root = Path(batch.root_path)
    runnable = [item for item in preview.items if item.action in (RESUME_MOVE, RESUME_CLOSE)]
    closed = [item for item in runnable if item.action == RESUME_CLOSE and item.operation is not None]
    messages: list[str] = []
    for item in closed:
        assert item.operation is not None
        history.update_operation(item.operation.id, STATUS_SKIPPED, error=item.reason)
        messages.append(f"Skipped {item.source.name}: {item.reason}")
    runnable = [item for item in runnable if item not in closed]
    operations = [_operation(index, root, item.planned or item.operation) for index, item in enumerate(runnable)]
    slots = [
        JournalSlot(
            planned_id=item.planned.id if item.planned else None,
            operation_id=item.operation.id if item.operation else None,
            resumed=True,
        )
        for item in runnable
    ]
    plan = OrganizePlan(
        root=root,
        organize_by="",
        collision_strategy=COLLISION_SKIP,
        operations=tuple(operations),
        root_identity=batch.root_identity,
    )
    outcome = run_operations(
        plan,
        operations,
        slots,
        history=history,
        batch_id=batch.id,
        cancel_event=cancel_event,
        progress=progress,
        verify_content=verify_content,
    )
    manual = preview.with_action(RESUME_MANUAL)
    messages.extend(
        f"{Path(item.source).name}: {item.reason}"
        for item in outcome.outcomes
        if item.reason and item.reason != CANCELLED_REASON
    )
    messages.extend(f"Left as is, {item.source.name}: {item.reason}" for item in manual)
    _finalize(batch.id, history)
    logger.info("Resumed batch %s: %d moved, %d recorded", batch.id, outcome.success_count, recorded)
    return ResumeResult(
        batch_id=batch.id,
        direction=DIRECTION_ORGANIZE,
        moved=outcome.success_count,
        recorded=recorded,
        skipped=len(closed) + outcome.skipped_count,
        failed=outcome.failed_count,
        manual=len(manual) + sum(1 for item in outcome.outcomes if not item.history_recorded),
        cancelled=outcome.cancelled,
        messages=tuple(messages),
    )


def _resume_undo(preview: ResumePreview, history: HistoryRepository, cancel_event: Cancellation | None) -> ResumeResult:
    batch = preview.batch
    recorded = skipped = 0
    for item in preview.items:
        operation = item.operation
        assert operation is not None  # Planned moves are never part of an undo.
        if item.action == RESUME_CLOSE:
            history.update_operation(operation.id, STATUS_SKIPPED, error=item.reason)
            skipped += 1
        elif item.action == RESUME_RECORD:
            if operation.status == STATUS_SUCCESS:
                history.set_undo_result(operation.id, UNDO_DONE)
            else:
                _record_as_moved(operation, history)  # Undo restores it below.
            recorded += 1
    manual = preview.with_action(RESUME_MANUAL)
    messages = [f"Left as is, {item.source.name}: {item.reason}" for item in manual]
    try:
        undo = undo_batch_locked(batch.id, history, cancel_event=cancel_event, finish_only=True)
    except UndoError as exc:
        # What was reconciled above is true either way; only the restore was refused.
        return ResumeResult(
            batch.id, DIRECTION_UNDO, 0, recorded, skipped, 1, len(manual), messages=(str(exc), *messages)
        )
    cancelled = cancel_event is not None and cancel_event.is_set()
    return ResumeResult(
        batch_id=batch.id,
        direction=DIRECTION_UNDO,
        moved=undo.restored,
        recorded=recorded,
        skipped=skipped + undo.skipped,
        failed=undo.failed,
        manual=len(manual),
        cancelled=cancelled,
        messages=(*undo.messages, *messages),
    )


def _finalize(batch_id: str, history: HistoryRepository) -> None:
    """Restate the batch from its rows: a resume changes some of them, not all."""
    moves = [op for op in history.list_operations(batch_id) if op.op_type == OP_MOVE]
    waiting = len(history.list_planned(batch_id))
    moved = sum(op.status == STATUS_SUCCESS for op in moves)
    failed = sum(op.status == STATUS_FAILED for op in moves)
    unresolved = sum(op.status in (STATUS_PENDING, STATUS_INTERRUPTED) for op in moves)
    note = f"Resumed: {moved} moved in total, {failed} failed, {waiting} not started"
    if unresolved:
        status = "interrupted"
        note += f", {unresolved} unverified. Check Recovery guidance."
    elif waiting:
        status = "cancelled"
    elif failed:
        status = "partial"
    else:
        status = "completed"
    try:
        history.finish_batch(batch_id, status, note)
    except Exception:
        logger.exception("Could not finalize resumed batch %s; its files are recorded individually", batch_id)


def _operation(index: int, root: Path, row: PlannedMove | OperationRecord | None) -> PlannedOperation:
    """Rebuild an approved move from the journal. Every field is checked again before it runs."""
    assert row is not None
    source, destination = Path(row.source_path or ""), Path(row.destination_path or "")
    try:
        relative = source.relative_to(root).as_posix()
        folder = destination.parent.relative_to(root).as_posix()
    except ValueError:
        relative, folder = source.name, ""  # Outside the batch folder: refused by the boundary checks.
    return PlannedOperation(
        index=index,
        source=source,
        source_relative=relative,
        size=-1 if row.size_bytes is None else row.size_bytes,
        modified_ns=-1 if row.modified_ns is None else row.modified_ns,
        file_id=row.file_id,
        category="",
        destination_folder="" if folder == "." else folder,
        destination=destination,
        status=STATUS_READY,
    )
