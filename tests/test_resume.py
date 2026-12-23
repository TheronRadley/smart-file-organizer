"""Resumable recovery: finishing interrupted batches safely from history."""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

import pytest

from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import (
    BATCH_ORGANIZE,
    OP_MOVE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_PENDING,
    STATUS_SUCCESS,
    UNDO_FAILED,
    ScanOptions,
)
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.recovery import recovery_steps
from smart_file_organizer.core.resume import (
    ACTION_COMPLETE_LINK,
    ACTION_MOVE,
    ACTION_RECONCILE,
    ResumeError,
    preview_resume,
    resume_batch,
    resume_or_undo,
)
from smart_file_organizer.core.scanner import file_identity, scan_folder
from smart_file_organizer.core.undo import UndoResult

from .conftest import make_file, symlinks_supported


def _record(
    history: HistoryRepository,
    root: Path,
    source: Path,
    destination: Path,
    *,
    status: str = STATUS_INTERRUPTED,
    content_sha256: str | None = None,
    dry_run: bool = False,
) -> tuple[str, int]:
    """Record a move the way history would, capturing real metadata."""
    probe = source if source.exists() else destination
    if probe.exists():
        stats = os.lstat(probe)
        size, modified_ns, fid = stats.st_size, stats.st_mtime_ns, file_identity(stats, probe)
    else:
        size, modified_ns, fid = 4, 1_700_000_000_000_000_000, None
    batch_id = history.create_batch(BATCH_ORGANIZE, root, dry_run=dry_run)
    operation_id = history.record_operation(
        batch_id,
        OP_MOVE,
        source=str(source),
        destination=str(destination),
        size=size,
        modified_ns=modified_ns,
        file_id=fid,
        status=status,
        content_sha256=content_sha256,
    )
    return batch_id, operation_id


def test_preview_and_resume_moves_file_still_at_source(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "report.pdf", b"data")
    destination = workspace / "Documents" / "report.pdf"
    batch_id, operation_id = _record(history, workspace, source, destination)

    preview = preview_resume(batch_id, history)
    (item,) = preview.items
    assert item.ready and item.action == ACTION_MOVE

    result = resume_batch(batch_id, history)
    assert result.moved == 1
    assert destination.read_bytes() == b"data"
    assert not source.exists()
    operation = history.list_operations(batch_id)[0]
    assert operation.id == operation_id
    assert operation.status == STATUS_SUCCESS
    assert history.get_batch(batch_id).status == "completed"


def test_resume_reconciles_move_that_finished_unrecorded(workspace: Path, history: HistoryRepository) -> None:
    source = workspace / "report.pdf"
    destination = make_file(workspace / "Documents" / "report.pdf", b"data")
    batch_id, _ = _record(history, workspace, source, destination)

    (item,) = preview_resume(batch_id, history).items
    assert item.ready and item.action == ACTION_RECONCILE

    result = resume_batch(batch_id, history)
    assert result.reconciled == 1
    assert result.moved == 0
    assert destination.read_bytes() == b"data"
    assert history.list_operations(batch_id)[0].status == STATUS_SUCCESS


def test_resume_completes_move_interrupted_after_linking(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "report.pdf", b"data")
    destination = workspace / "Documents" / "report.pdf"
    destination.parent.mkdir(parents=True)
    os.link(source, destination)  # both names, one file: stopped mid-move
    batch_id, _ = _record(history, workspace, source, destination)

    (item,) = preview_resume(batch_id, history).items
    assert item.ready and item.action == ACTION_COMPLETE_LINK

    result = resume_batch(batch_id, history)
    assert result.completed_links == 1
    assert not source.exists()
    assert destination.read_bytes() == b"data"
    assert history.list_operations(batch_id)[0].status == STATUS_SUCCESS


def test_resume_leaves_two_different_files_at_both_locations_alone(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "report.pdf", b"original")
    destination = make_file(workspace / "Documents" / "report.pdf", b"someone else")
    batch_id, _ = _record(history, workspace, source, destination)

    (item,) = preview_resume(batch_id, history).items
    assert not item.ready
    assert "neither copy will be touched" in item.reason

    result = resume_batch(batch_id, history)
    assert result.skipped == 1
    assert source.read_bytes() == b"original"
    assert destination.read_bytes() == b"someone else"
    assert history.get_batch(batch_id).status == "partial"


def test_resume_refuses_file_changed_since_recording(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "report.pdf", b"data")
    destination = workspace / "Documents" / "report.pdf"
    batch_id, _ = _record(history, workspace, source, destination)
    source.write_bytes(b"changed content")  # size and mtime now differ

    (item,) = preview_resume(batch_id, history).items
    assert not item.ready
    result = resume_batch(batch_id, history)
    assert result.moved == 0
    assert source.read_bytes() == b"changed content"
    assert not destination.exists()


def test_resume_refuses_same_metadata_content_replacement_via_recorded_hash(
    workspace: Path, history: HistoryRepository
) -> None:
    source = make_file(workspace / "report.pdf", b"data")
    destination = workspace / "Documents" / "report.pdf"
    digest = hashlib.sha256(b"data").hexdigest()
    batch_id, _ = _record(history, workspace, source, destination, content_sha256=digest)
    stats = os.lstat(source)
    source.write_bytes(b"evil")  # same size, same inode
    os.utime(source, ns=(stats.st_atime_ns, stats.st_mtime_ns))

    (item,) = preview_resume(batch_id, history).items
    assert not item.ready
    assert "hash" in item.reason
    result = resume_batch(batch_id, history)
    assert result.moved == 0
    assert source.read_bytes() == b"evil"
    assert not destination.exists()


def test_resume_reports_file_at_neither_location(workspace: Path, history: HistoryRepository) -> None:
    source = workspace / "report.pdf"
    destination = workspace / "Documents" / "report.pdf"
    batch_id, _ = _record(history, workspace, source, destination)

    (item,) = preview_resume(batch_id, history).items
    assert not item.ready
    assert "neither" in item.reason
    result = resume_batch(batch_id, history)
    assert result.resolved == 0
    assert history.list_operations(batch_id)[0].status == STATUS_INTERRUPTED


def test_failed_move_can_be_resumed(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "locked.pdf", b"data")
    destination = workspace / "Documents" / "locked.pdf"
    batch_id, _ = _record(history, workspace, source, destination, status=STATUS_FAILED)
    result = resume_batch(batch_id, history)
    assert result.moved == 1
    assert destination.exists()


def test_pending_move_can_be_resumed(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "report.pdf", b"data")
    destination = workspace / "Documents" / "report.pdf"
    batch_id, _ = _record(history, workspace, source, destination, status=STATUS_PENDING)
    assert resume_batch(batch_id, history).moved == 1


def test_cancelled_resume_changes_nothing_and_can_be_run_again(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "report.pdf", b"data")
    destination = workspace / "Documents" / "report.pdf"
    batch_id, _ = _record(history, workspace, source, destination)

    cancelled = threading.Event()
    cancelled.set()
    result = resume_batch(batch_id, history, cancel_event=cancelled)
    assert result.cancelled
    assert result.moved == 0
    assert source.exists() and not destination.exists()

    result = resume_batch(batch_id, history)
    assert result.moved == 1
    assert destination.exists()


def test_resume_creates_missing_destination_folder(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "report.pdf", b"data")
    destination = workspace / "Documents" / "2024" / "report.pdf"
    batch_id, _ = _record(history, workspace, source, destination)
    result = resume_batch(batch_id, history)
    assert result.moved == 1
    assert destination.read_bytes() == b"data"


def test_resume_refuses_destination_folder_that_is_now_a_link(workspace: Path, history: HistoryRepository) -> None:
    if not symlinks_supported(workspace):
        pytest.skip("symlinks unavailable")
    outside = workspace.parent / "outside-resume-target"
    outside.mkdir(exist_ok=True)
    source = make_file(workspace / "report.pdf", b"data")
    link_dir = workspace / "Documents"
    link_dir.symlink_to(outside, target_is_directory=True)
    destination = link_dir / "report.pdf"
    batch_id, _ = _record(history, workspace, source, destination)

    (item,) = preview_resume(batch_id, history).items
    assert not item.ready
    result = resume_batch(batch_id, history)
    assert result.moved == 0
    assert source.exists()
    assert not (outside / "report.pdf").exists()


def test_resume_with_verification_records_hash(workspace: Path, history: HistoryRepository) -> None:
    source = make_file(workspace / "report.pdf", b"data")
    destination = workspace / "Documents" / "report.pdf"
    batch_id, _ = _record(history, workspace, source, destination)
    result = resume_batch(batch_id, history, verify_content_hash=True)
    assert result.moved == 1
    (operation,) = history.list_operations(batch_id)
    assert operation.content_sha256 == hashlib.sha256(b"data").hexdigest()
    assert operation.hash_verified is True


def test_resume_unknown_and_dry_run_batches_are_refused(history: HistoryRepository, workspace: Path) -> None:
    with pytest.raises(ResumeError, match="no longer exists"):
        resume_batch("missing", history)
    source = make_file(workspace / "report.pdf", b"data")
    batch_id, _ = _record(history, workspace, source, workspace / "Documents" / "report.pdf", dry_run=True)
    with pytest.raises(ResumeError, match="dry run"):
        resume_batch(batch_id, history)


def test_resume_or_undo_retries_a_failed_undo(
    workspace: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    make_file(workspace / "report.pdf", b"data")
    plan = build_plan(scan_folder(workspace, options), classifier)
    outcome = execute_plan(plan, history=history)
    assert outcome.success_count == 1
    (operation,) = [op for op in history.list_operations(outcome.batch_id) if op.op_type == "move"]
    history.set_undo_result(operation.id, UNDO_FAILED, "Access denied")
    history.set_batch_status(outcome.batch_id, "undo_partial", "Undo stopped")

    result = resume_or_undo(outcome.batch_id, history)
    assert isinstance(result, UndoResult)
    assert result.restored == 1
    assert (workspace / "report.pdf").read_bytes() == b"data"
    assert not (workspace / "Documents" / "report.pdf").exists()


def test_recovery_guidance_hash_check_distinguishes_replacement(workspace: Path, history: HistoryRepository) -> None:
    source = workspace / "report.pdf"
    destination = make_file(workspace / "Documents" / "report.pdf", b"evil")
    digest = hashlib.sha256(b"data").hexdigest()
    batch_id, _ = _record(history, workspace, source, destination, content_sha256=digest)

    (step,) = recovery_steps(batch_id, history)
    assert "was not recorded" in step.detail  # metadata-only view

    (checked,) = recovery_steps(batch_id, history, verify_hashes=True)
    assert "does not match the content hash" in checked.detail
    assert "Do not resume" in checked.next_action
