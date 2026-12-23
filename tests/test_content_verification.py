"""Optional SHA-256 verification: what it detects, what it refuses, and what it costs when off."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path

import pytest

from smart_file_organizer.config import Settings, settings_from_dict
from smart_file_organizer.core import organizer
from smart_file_organizer.core.classifier import Classifier
from smart_file_organizer.core.export import history_export
from smart_file_organizer.core.hashing import HashCancelled, hash_file_at
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import (
    OP_CREATE_FOLDER,
    OP_MOVE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    ScanOptions,
)
from smart_file_organizer.core.organizer import CONTENT_MISMATCH_REASON, build_plan, execute_plan
from smart_file_organizer.core.resume import preview_resume, resume_batch
from smart_file_organizer.core.scanner import scan_folder
from smart_file_organizer.core.undo import UndoError, preview_undo, undo_batch
from smart_file_organizer.core.watcher import FolderWatcher, WatchConfig

from .conftest import make_file


def _plan(root: Path):
    return build_plan(scan_folder(root, ScanOptions()), Classifier())


def _move(history: HistoryRepository, batch_id: str):
    (operation,) = [op for op in history.list_operations(batch_id) if op.op_type == OP_MOVE]
    return operation


def _edit_keeping_metadata(path: Path, content: bytes) -> None:
    """Change the bytes but not the size, timestamp or file ID: only a hash can notice."""
    stats = path.stat()
    assert len(content) == stats.st_size
    with path.open("r+b") as handle:
        handle.write(content)
    os.utime(path, ns=(stats.st_atime_ns, stats.st_mtime_ns))
    assert path.stat().st_mtime_ns == stats.st_mtime_ns


def test_off_by_default_and_reads_no_content(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert Settings().verify_content is False
    make_file(workspace / "report.pdf", b"content")

    def unexpected(*_args, **_kwargs):
        raise AssertionError("content was read although verification is off")

    monkeypatch.setattr(organizer, "hash_file_at", unexpected)
    outcome = execute_plan(_plan(workspace), history=history)
    assert outcome.success_count == 1 and outcome.outcomes[0].content_verified is None
    assert _move(history, outcome.batch_id).content_hash is None


@pytest.mark.parametrize("content", [b"", b"x", b"y" * (3 * 1024 * 1024 + 7)], ids=["empty", "tiny", "multi-block"])
def test_verified_move_records_the_sha256(workspace: Path, history: HistoryRepository, content: bytes) -> None:
    make_file(workspace / "report.pdf", content)
    outcome = execute_plan(_plan(workspace), history=history, verify_content=True)
    assert outcome.outcomes[0].content_verified is True and outcome.content_mismatches == 0
    operation = _move(history, outcome.batch_id)
    assert operation.content_hash == hashlib.sha256(content).hexdigest()
    assert operation.content_verified is True and operation.error is None
    assert undo_batch(outcome.batch_id, history).fully_reversed


def test_change_during_the_move_is_reported_even_when_metadata_matches(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_file(workspace / "report.pdf", b"original")
    real_move = organizer.move_no_overwrite

    def move_then_edit(source: Path, destination: Path, **kwargs) -> None:
        real_move(source, destination, **kwargs)
        _edit_keeping_metadata(destination, b"tampered")

    monkeypatch.setattr(organizer, "move_no_overwrite", move_then_edit)
    outcome = execute_plan(_plan(workspace), history=history, verify_content=True)
    result = outcome.outcomes[0]
    assert result.status == STATUS_SUCCESS, "the move did happen; only the content check failed"
    assert result.content_verified is False and result.reason == CONTENT_MISMATCH_REASON
    assert outcome.content_mismatches == 1
    operation = _move(history, outcome.batch_id)
    assert operation.content_verified is False and operation.error == CONTENT_MISMATCH_REASON
    assert "1 changed during the move" in history.get_batch(outcome.batch_id).note


def test_unreadable_file_is_not_moved_and_leaves_no_empty_folder(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_file(workspace / "report.pdf", b"content")

    def unreadable(path: Path, **_kwargs):
        raise PermissionError(13, "Permission denied", str(path))

    with monkeypatch.context() as patch:
        patch.setattr(organizer, "hash_file_at", unreadable)
        outcome = execute_plan(_plan(workspace), history=history, verify_content=True)
    assert outcome.outcomes[0].status == STATUS_FAILED
    assert source.read_bytes() == b"content" and not (workspace / "Documents").exists()
    operations = history.list_operations(outcome.batch_id)
    assert not any(op.op_type == OP_CREATE_FOLDER for op in operations)
    assert "could not be read" in (_move(history, outcome.batch_id).error or "")
    assert resume_batch(outcome.batch_id, history, verify_content=True).moved == 1


def test_cancelling_while_hashing_moves_nothing_and_can_be_resumed(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_file(workspace / "report.pdf", b"content")

    def cancelled(*_args, **_kwargs):
        raise HashCancelled

    with monkeypatch.context() as patch:
        patch.setattr(organizer, "hash_file_at", cancelled)
        outcome = execute_plan(_plan(workspace), history=history, verify_content=True)
    assert outcome.cancelled and outcome.outcomes[0].status == STATUS_SKIPPED and source.exists()
    assert history.get_batch(outcome.batch_id).planned_count == 1
    assert resume_batch(outcome.batch_id, history, verify_content=True).moved == 1
    assert [op.content_verified for op in history.list_operations(outcome.batch_id) if op.status == STATUS_SUCCESS][
        -1
    ] is True


def test_cancelling_the_second_read_keeps_the_completed_move(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_file(workspace / "report.pdf", b"content")
    stop = threading.Event()
    real_move = organizer.move_no_overwrite

    def move_then_cancel(source: Path, destination: Path, **kwargs) -> None:
        real_move(source, destination, **kwargs)
        stop.set()

    monkeypatch.setattr(organizer, "move_no_overwrite", move_then_cancel)
    outcome = execute_plan(_plan(workspace), history=history, verify_content=True, cancel_event=stop)
    assert outcome.outcomes[0].status == STATUS_SUCCESS and outcome.outcomes[0].content_verified is None
    operation = _move(history, outcome.batch_id)
    assert operation.status == STATUS_SUCCESS and operation.content_hash and operation.content_verified is None


def test_undo_refuses_a_file_whose_bytes_changed_behind_its_metadata(
    workspace: Path, history: HistoryRepository
) -> None:
    make_file(workspace / "report.pdf", b"original")
    outcome = execute_plan(_plan(workspace), history=history, verify_content=True)
    moved = workspace / "Documents" / "report.pdf"
    _edit_keeping_metadata(moved, b"tampered")

    assert preview_undo(outcome.batch_id, history).can_undo, "metadata alone cannot reveal this change"
    assert not preview_undo(outcome.batch_id, history, verify_content=True).can_undo
    with pytest.raises(UndoError, match="SHA-256"):
        undo_batch(outcome.batch_id, history)
    assert moved.read_bytes() == b"tampered" and not (workspace / "report.pdf").exists()


def test_cancelled_undo_during_the_content_check_changes_nothing(workspace: Path, history: HistoryRepository) -> None:
    make_file(workspace / "report.pdf", b"original")
    outcome = execute_plan(_plan(workspace), history=history, verify_content=True)
    stop = threading.Event()
    stop.set()
    with pytest.raises(UndoError, match="No files were changed"):
        undo_batch(outcome.batch_id, history, cancel_event=stop)
    assert (workspace / "Documents" / "report.pdf").exists()


@pytest.mark.parametrize("tampered", [False, True])
def test_resume_compares_the_hash_before_recording_a_crashed_move(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch, tampered: bool
) -> None:
    make_file(workspace / "report.pdf", b"original")
    real_move = organizer.move_no_overwrite

    class Crash(BaseException):
        pass

    def move_then_crash(source: Path, destination: Path, **kwargs) -> None:
        real_move(source, destination, **kwargs)
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(organizer, "move_no_overwrite", move_then_crash)
        with pytest.raises(Crash):
            execute_plan(_plan(workspace), history=history, verify_content=True)
    history.recover_interrupted()
    batch_id = history.list_batches()[0].id
    if tampered:
        _edit_keeping_metadata(workspace / "Documents" / "report.pdf", b"tampered")
    assert preview_resume(batch_id, history).can_resume
    result = resume_batch(batch_id, history)
    operation = _move(history, batch_id)
    if tampered:
        assert result.manual == 1 and operation.status == STATUS_INTERRUPTED
    else:
        assert result.recorded == 1 and operation.status == STATUS_SUCCESS and operation.content_verified is True


def test_failing_to_store_the_check_result_does_not_fail_the_move(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_file(workspace / "report.pdf", b"original")

    def broken(*_args, **_kwargs) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(history, "set_content_result", broken)
    outcome = execute_plan(_plan(workspace), history=history, verify_content=True)
    assert outcome.success_count == 1 and outcome.outcomes[0].content_verified is True
    assert _move(history, outcome.batch_id).status == STATUS_SUCCESS


def test_monitoring_follows_the_setting(workspace: Path, history: HistoryRepository) -> None:
    make_file(workspace / "report.pdf", b"original")
    settings = Settings(watch_auto_apply=True, verify_content=True)
    now = [time.time()]
    watcher = FolderWatcher(
        workspace, WatchConfig.from_settings(settings), classifier=Classifier(), history=history, clock=lambda: now[0]
    )
    outcomes = watcher.poll_once()
    now[0] += 60
    outcomes += watcher.poll_once()
    (outcome,) = outcomes
    assert outcome.outcomes[0].content_verified is True


def test_hash_refuses_a_file_other_than_the_approved_one(tmp_path: Path) -> None:
    path = make_file(tmp_path / "a.bin", b"12345")
    stats = path.stat()
    with pytest.raises(OSError):
        hash_file_at(path, expected_size=stats.st_size + 1)
    with pytest.raises(OSError):
        hash_file_at(path, expected_size=stats.st_size, expected_modified_ns=stats.st_mtime_ns + 1)
    with pytest.raises(OSError):
        hash_file_at(path, expected_identity="not-this-file")
    assert hash_file_at(path, expected_size=5) == hashlib.sha256(b"12345").hexdigest()


def test_setting_survives_a_round_trip_and_rejects_other_types() -> None:
    assert settings_from_dict({"verify_content": True}).verify_content is True
    assert settings_from_dict({"verify_content": "yes"}).verify_content is False


def test_export_lists_hashes_and_moves_that_never_started(workspace: Path, history: HistoryRepository) -> None:
    for name in ("a.pdf", "b.pdf"):
        make_file(workspace / name, name.encode())
    stop = threading.Event()
    execute_plan(
        _plan(workspace), history=history, verify_content=True, cancel_event=stop, progress=lambda *_: stop.set()
    )
    export = history_export(history)
    moved = next(row for row in export.rows if row["status"] == STATUS_SUCCESS and row["operation"] == OP_MOVE)
    assert moved["content_sha256"] == hashlib.sha256(b"a.pdf").hexdigest() and moved["content_verified"] is True
    (waiting,) = [row for row in export.rows if row["status"] == "not started"]
    assert waiting["source"].endswith("b.pdf") and set(waiting) == set(export.columns)
    assert export.summary["not_started"] == 1
