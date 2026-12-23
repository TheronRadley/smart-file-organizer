"""Resuming finishes what the journal proves is unfinished, and never guesses about the rest."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from smart_file_organizer.core import organizer
from smart_file_organizer.core import undo as undo_module
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import (
    BATCH_WATCH,
    OP_MOVE,
    STATUS_INTERRUPTED,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    UNDO_DONE,
    UNDO_PENDING,
    BatchOutcome,
    ScanOptions,
)
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.resume import (
    DIRECTION_UNDO,
    RESUME_CLOSE,
    RESUME_MANUAL,
    RESUME_MOVE,
    RESUME_RECORD,
    ResumeError,
    preview_resume,
    resume_batch,
)
from smart_file_organizer.core.scanner import scan_folder
from smart_file_organizer.core.undo import undo_batch
from smart_file_organizer.database.db import Database

from .conftest import make_file


class Crash(BaseException):
    """Stands in for the process dying: nothing in the app catches it."""


def _plan(root: Path):
    return build_plan(scan_folder(root, ScanOptions()), organizer.Classifier())


def _files(root: Path, count: int) -> list[Path]:
    return [make_file(root / f"file{index}.pdf", f"content {index}".encode()) for index in range(count)]


def _moves(history: HistoryRepository, batch_id: str) -> dict[str, str]:
    return {
        Path(op.source_path or "").name: op.status for op in history.list_operations(batch_id) if op.op_type == OP_MOVE
    }


def _crash_on(monkeypatch: pytest.MonkeyPatch, name: str, *, after_move: bool) -> None:
    """Die while moving ``name``: either just before the rename or just after it."""
    real_move = organizer.move_no_overwrite

    def move(source: Path, destination: Path, **kwargs) -> None:
        if source.name != name:
            return real_move(source, destination, **kwargs)
        if after_move:
            real_move(source, destination, **kwargs)
        raise Crash

    monkeypatch.setattr(organizer, "move_no_overwrite", move)


def _crashed_batch(root: Path, history: HistoryRepository, monkeypatch, name: str, *, after_move: bool) -> str:
    with monkeypatch.context() as patch:
        _crash_on(patch, name, after_move=after_move)
        with pytest.raises(Crash):
            execute_plan(_plan(root), history=history)
    history.recover_interrupted()  # What the next start does.
    return history.list_batches()[0].id


def _cancelled_batch(root: Path, history: HistoryRepository, after: int = 1) -> BatchOutcome:
    stop = threading.Event()
    return execute_plan(
        _plan(root),
        history=history,
        cancel_event=stop,
        progress=lambda done, _total: stop.set() if done == after else None,
    )


def test_crash_before_the_rename_resumes_that_file_and_every_file_after_it(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace, 4)
    batch_id = _crashed_batch(workspace, history, monkeypatch, "file1.pdf", after_move=False)
    assert history.get_batch(batch_id).planned_count == 2, "files the batch never reached must survive the crash"

    preview = preview_resume(batch_id, history)
    assert [item.source.name for item in preview.with_action(RESUME_MOVE)] == ["file1.pdf", "file2.pdf", "file3.pdf"]
    result = resume_batch(batch_id, history)

    assert (result.moved, result.recorded, result.manual, result.finished) == (3, 0, 0, True)
    assert sorted(path.name for path in (workspace / "Documents").iterdir()) == [f"file{n}.pdf" for n in range(4)]
    assert set(_moves(history, batch_id).values()) == {STATUS_SUCCESS}
    batch = history.get_batch(batch_id)
    assert batch.status == "completed" and not batch.needs_recovery and batch.planned_count == 0
    # One batch, so one Undo reverses the part before the crash and the part after it.
    assert undo_batch(batch_id, history).restored == 4
    assert sorted(path.name for path in workspace.iterdir()) == [f"file{n}.pdf" for n in range(4)]


def test_crash_after_the_rename_records_the_move_so_undo_can_reverse_it(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace, 2)
    batch_id = _crashed_batch(workspace, history, monkeypatch, "file0.pdf", after_move=True)
    assert [item.source.name for item in preview_resume(batch_id, history).with_action(RESUME_RECORD)] == ["file0.pdf"]

    result = resume_batch(batch_id, history)
    assert (result.recorded, result.moved) == (1, 1)
    assert undo_batch(batch_id, history).fully_reversed
    assert (workspace / "file0.pdf").read_bytes() == b"content 0"


def test_previewing_a_resume_changes_nothing(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace, 3)
    batch_id = _crashed_batch(workspace, history, monkeypatch, "file1.pdf", after_move=True)
    before = (history.list_operations(batch_id), history.list_planned(batch_id), sorted(workspace.rglob("*")))
    preview_resume(batch_id, history)
    assert before == (history.list_operations(batch_id), history.list_planned(batch_id), sorted(workspace.rglob("*")))


def test_cancelled_batch_resumes_only_what_was_approved(workspace: Path, history: HistoryRepository) -> None:
    _files(workspace, 3)
    outcome = _cancelled_batch(workspace, history)
    assert outcome.success_count == 1 and history.get_batch(outcome.batch_id).planned_count == 2
    late = make_file(workspace / "late.pdf")

    result = resume_batch(outcome.batch_id, history)
    assert result.moved == 2 and result.finished
    assert late.exists(), "a file that was never in the approved preview must not be moved"
    assert history.get_batch(outcome.batch_id).status == "completed"


def test_cancelling_at_the_last_moment_keeps_the_file_resumable(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    from smart_file_organizer.core.fileops import MoveCancelled

    _files(workspace, 1)

    def cancel(source: Path, *_args, **_kwargs) -> None:
        raise MoveCancelled(source)

    with monkeypatch.context() as patch:
        patch.setattr(organizer, "move_no_overwrite", cancel)
        outcome = execute_plan(_plan(workspace), history=history)
    assert outcome.cancelled and history.get_batch(outcome.batch_id).planned_count == 1
    assert resume_batch(outcome.batch_id, history).moved == 1


def test_a_resume_can_itself_be_cancelled_and_resumed(workspace: Path, history: HistoryRepository) -> None:
    _files(workspace, 4)
    outcome = _cancelled_batch(workspace, history)
    stop = threading.Event()
    partial = resume_batch(outcome.batch_id, history, cancel_event=stop, progress=lambda *_: stop.set())
    assert partial.cancelled and partial.moved == 1 and not partial.finished
    batch = history.get_batch(outcome.batch_id)
    assert batch.status == "cancelled" and batch.planned_count == 2
    assert resume_batch(outcome.batch_id, history).moved == 2
    assert history.get_batch(outcome.batch_id).status == "completed"


def test_failed_move_is_retried_once_its_cause_is_fixed(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace, 2)
    real_move = organizer.move_no_overwrite

    def locked(source: Path, destination: Path, **kwargs) -> None:
        if source.name == "file0.pdf":
            raise PermissionError(13, "Permission denied", str(source))
        real_move(source, destination, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(organizer, "move_no_overwrite", locked)
        outcome = execute_plan(_plan(workspace), history=history)
        still_locked = resume_batch(outcome.batch_id, history)
    assert still_locked.failed == 1 and history.get_batch(outcome.batch_id).status == "partial"
    assert resume_batch(outcome.batch_id, history).moved == 1
    batch = history.get_batch(outcome.batch_id)
    assert batch.status == "completed" and not batch.needs_recovery
    assert len(_moves(history, outcome.batch_id)) == 2, "a retry updates its own row instead of adding another"


def test_edited_or_blocked_files_are_closed_with_a_reason_and_not_moved(
    workspace: Path, history: HistoryRepository
) -> None:
    _files(workspace, 4)
    outcome = _cancelled_batch(workspace, history)
    (workspace / "file1.pdf").write_bytes(b"edited after approval")
    occupied = make_file(workspace / "Documents" / "file2.pdf", b"someone else's file")

    result = resume_batch(outcome.batch_id, history)
    assert (result.moved, result.skipped) == (1, 2)
    assert (workspace / "file1.pdf").read_bytes() == b"edited after approval"
    assert occupied.read_bytes() == b"someone else's file"
    assert (workspace / "file2.pdf").read_bytes() == b"content 2"
    assert any("changed after the preview" in message for message in result.messages)
    assert any("occupied" in message for message in result.messages)
    assert history.get_batch(outcome.batch_id).planned_count == 0


def test_failed_file_edited_since_does_not_stay_unresolved_forever(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    (source,) = _files(workspace, 1)

    def refuse(path: Path, *_args, **_kwargs) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    with monkeypatch.context() as patch:
        patch.setattr(organizer, "move_no_overwrite", refuse)
        outcome = execute_plan(_plan(workspace), history=history)
    source.write_bytes(b"saved again once the editor released it")
    result = resume_batch(outcome.batch_id, history)
    assert result.moved == 0 and result.skipped == 1
    assert source.read_bytes() == b"saved again once the editor released it"
    assert not history.get_batch(outcome.batch_id).needs_recovery


def test_uncertain_files_are_left_exactly_as_they_are(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace, 1)
    batch_id = _crashed_batch(workspace, history, monkeypatch, "file0.pdf", after_move=True)
    moved = workspace / "Documents" / "file0.pdf"
    moved.write_bytes(b"edited after the crash")

    preview = preview_resume(batch_id, history)
    assert [item.action for item in preview.items] == [RESUME_MANUAL] and not preview.can_resume
    result = resume_batch(batch_id, history)
    assert (result.moved, result.recorded, result.manual) == (0, 0, 1)
    assert moved.read_bytes() == b"edited after the crash"
    assert history.get_batch(batch_id).needs_recovery


def test_missing_folder_does_not_write_off_the_waiting_files(workspace: Path, history: HistoryRepository) -> None:
    """An unplugged drive must not turn every waiting file into 'no longer exists'."""
    _files(workspace, 3)
    outcome = _cancelled_batch(workspace, history)
    unplugged = workspace.rename(workspace.with_name("unplugged"))
    with pytest.raises(ResumeError, match="not available"):
        resume_batch(outcome.batch_id, history)
    workspace.mkdir()  # A different folder at the same path is not the approved one either.
    with pytest.raises(ResumeError, match="replaced or moved"):
        resume_batch(outcome.batch_id, history)
    assert history.get_batch(outcome.batch_id).planned_count == 2

    workspace.rmdir()
    unplugged.rename(workspace)
    assert resume_batch(outcome.batch_id, history).moved == 2


def test_file_moved_by_a_later_batch_is_not_recorded_twice(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two batches claiming one move would let the second Undo act on a file it did not move."""
    _files(workspace, 1)
    first = _crashed_batch(workspace, history, monkeypatch, "file0.pdf", after_move=False)
    later = execute_plan(_plan(workspace), history=history)
    assert later.success_count == 1
    assert [item.action for item in preview_resume(first, history).items] == [RESUME_CLOSE]
    result = resume_batch(first, history)
    assert (result.recorded, result.skipped) == (0, 1)
    assert _moves(history, first) == {"file0.pdf": STATUS_SKIPPED}
    assert undo_batch(later.batch_id, history).fully_reversed


def test_both_locations_holding_the_file_need_a_person(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    (source,) = _files(workspace, 1)
    batch_id = _crashed_batch(workspace, history, monkeypatch, "file0.pdf", after_move=False)
    twin = workspace / "Documents" / "file0.pdf"
    try:
        os.link(source, twin)
    except OSError:
        pytest.skip("Hard links are unavailable")
    result = resume_batch(batch_id, history)
    assert result.manual == 1 and result.moved == 0
    assert source.exists() and twin.exists()


# ----- resuming an undo ----------------------------------------------------


def _crash_during_undo(batch_id: str, history: HistoryRepository, monkeypatch, name: str, *, after_move: bool) -> None:
    real_move = undo_module.move_no_overwrite

    def move(source: Path, destination: Path, **kwargs) -> None:
        if source.name != name:
            return real_move(source, destination, **kwargs)
        if after_move:
            real_move(source, destination, **kwargs)
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(undo_module, "move_no_overwrite", move)
        with pytest.raises(Crash):
            undo_batch(batch_id, history)
    history.recover_interrupted()


@pytest.mark.parametrize("after_move", [False, True])
def test_interrupted_undo_is_finished_not_reversed(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch, after_move: bool
) -> None:
    _files(workspace, 3)
    batch_id = execute_plan(_plan(workspace), history=history).batch_id
    _crash_during_undo(batch_id, history, monkeypatch, "file1.pdf", after_move=after_move)
    assert any(op.undo_status == UNDO_PENDING for op in history.list_operations(batch_id))

    assert preview_resume(batch_id, history).direction == DIRECTION_UNDO
    result = resume_batch(batch_id, history)
    assert result.finished and result.recorded == int(after_move)
    assert sorted(path.name for path in workspace.iterdir()) == ["file0.pdf", "file1.pdf", "file2.pdf"]
    batch = history.get_batch(batch_id)
    assert batch.status == "undone" and not batch.needs_recovery and batch.note == "Reversed 3 move(s)"
    with pytest.raises(ResumeError, match="nothing to resume"):
        resume_batch(batch_id, history)


def test_undo_that_restored_everything_but_never_closed_is_completed(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace, 1)
    batch_id = execute_plan(_plan(workspace), history=history).batch_id

    def crash(*_args, **_kwargs) -> None:
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(undo_module, "remove_recorded_directory", crash)
        with pytest.raises(Crash):
            undo_batch(batch_id, history)
    assert (workspace / "Documents").is_dir()
    history.recover_interrupted()
    assert history.get_batch(batch_id).status == "undo_partial", "it must not look like a finished batch"
    assert preview_resume(batch_id, history).can_resume
    resume_batch(batch_id, history)
    assert not (workspace / "Documents").exists() and history.get_batch(batch_id).status == "undone"


def test_undoing_a_cancelled_batch_drops_the_moves_that_never_ran(workspace: Path, history: HistoryRepository) -> None:
    _files(workspace, 3)
    outcome = _cancelled_batch(workspace, history)
    assert undo_batch(outcome.batch_id, history).fully_reversed
    assert history.get_batch(outcome.batch_id).planned_count == 0
    with pytest.raises(ResumeError, match="nothing to resume"):
        resume_batch(outcome.batch_id, history)
    assert not (workspace / "Documents").exists()


def test_undo_resume_also_brings_back_a_forward_move_that_was_never_recorded(
    workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _files(workspace, 3)
    batch_id = _crashed_batch(workspace, history, monkeypatch, "file1.pdf", after_move=True)
    first = undo_batch(batch_id, history)
    assert first.restored == 1 and first.needs_recovery
    result = resume_batch(batch_id, history)
    assert result.direction == DIRECTION_UNDO and result.recorded == 1 and result.moved == 1
    assert sorted(path.name for path in workspace.iterdir()) == ["file0.pdf", "file1.pdf", "file2.pdf"]
    assert history.get_batch(batch_id).status == "undone"


def test_cancelled_undo_that_restored_nothing_keeps_the_waiting_moves(
    workspace: Path, history: HistoryRepository
) -> None:
    _files(workspace, 3)
    outcome = _cancelled_batch(workspace, history)
    stop = threading.Event()
    stop.set()
    assert undo_batch(outcome.batch_id, history, cancel_event=stop).restored == 0
    assert history.get_batch(outcome.batch_id).planned_count == 2


# ----- limits --------------------------------------------------------------


def test_unattended_moves_are_not_queued(workspace: Path, history: HistoryRepository) -> None:
    """The watcher finds them again itself, and re-checks that they are stable first."""
    _files(workspace, 2)
    stop = threading.Event()
    outcome = execute_plan(
        _plan(workspace),
        history=history,
        kind=BATCH_WATCH,
        exact_destinations=False,
        cancel_event=stop,
        progress=lambda *_: stop.set(),
    )
    assert outcome.cancelled and history.get_batch(outcome.batch_id).planned_count == 0


def test_clean_unknown_and_busy_batches_are_refused(workspace: Path, history: HistoryRepository) -> None:
    from smart_file_organizer.core.operation_guard import operation_lock

    _files(workspace, 2)
    with pytest.raises(ResumeError, match="no longer exists"):
        resume_batch("missing", history)
    outcome = _cancelled_batch(workspace, history)
    with operation_lock(workspace) as acquired:
        assert acquired
        with pytest.raises(ResumeError, match="already running"):
            resume_batch(outcome.batch_id, history)
    assert resume_batch(outcome.batch_id, history).finished
    with pytest.raises(ResumeError, match="nothing to resume"):
        resume_batch(outcome.batch_id, history)


def test_clearing_history_also_clears_waiting_moves(
    workspace: Path, history: HistoryRepository, database: Database
) -> None:
    _files(workspace, 2)
    _cancelled_batch(workspace, history)
    history.clear()
    assert database.query("SELECT COUNT(*) AS n FROM planned_moves")[0]["n"] == 0


# ----- a real process, really killed --------------------------------------

_WORKER = """
import sys
from pathlib import Path
from smart_file_organizer.core.classifier import Classifier
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import ScanOptions
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.scanner import scan_folder
from smart_file_organizer.database.db import Database
from smart_file_organizer.core.undo import undo_batch
root, database, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
history = HistoryRepository(Database(database))
print("ready", flush=True)
if mode == "undo":
    undo_batch(history.list_batches()[0].id, history)
else:
    execute_plan(build_plan(scan_folder(root, ScanOptions()), Classifier()), history=history)
"""


def _kill_midway(root: Path, database: Path, mode: str, reached) -> bool:
    """Run the batch in a child process and kill it once ``reached``. False when it finished first."""
    source_dir = Path(organizer.__file__).resolve().parents[2]
    process = subprocess.Popen(
        [sys.executable, "-c", _WORKER, str(root), str(database), mode],
        env={**os.environ, "PYTHONPATH": str(source_dir)},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None and process.stdout.readline().strip() == "ready"
        deadline = time.monotonic() + 60
        while not reached() and process.poll() is None:
            assert time.monotonic() < deadline
        killed = process.poll() is None
    finally:
        process.kill()  # SIGKILL or TerminateProcess: no cleanup code runs.
        process.communicate()
    return killed


@pytest.mark.checklist("2", "A killed process loses no file; the batch, then its undo, resumes to completion")
@pytest.mark.parametrize("stop_after", [1, 40, 150])
def test_killed_process_loses_no_file_and_resumes_to_completion(tmp_path: Path, workspace: Path, stop_after) -> None:
    total = 300
    expected = {path.name: path.read_bytes() for path in _files(workspace, total)}
    documents, database = workspace / "Documents", tmp_path / "killed.sqlite3"

    def contents() -> dict[str, bytes]:
        found: dict[str, bytes] = {}
        for path in (*workspace.glob("*.pdf"), *documents.glob("*.pdf")):
            assert path.name not in found, f"{path.name} exists in both places"
            found[path.name] = path.read_bytes()
        return found

    if not _kill_midway(workspace, database, "organize", lambda: len(list(documents.glob("*.pdf"))) >= stop_after):
        pytest.skip("The batch finished before it could be killed")
    assert contents() == expected, "every file must be at exactly one of its two locations"

    db = Database(database)
    try:
        history = HistoryRepository(db)
        history.recover_interrupted()
        (batch,) = history.list_batches()
        assert batch.status == "interrupted"
        result = resume_batch(batch.id, history)
        assert result.finished, result.messages
        assert not list(workspace.glob("*.pdf")) and contents() == expected
        assert history.get_batch(batch.id).status == "completed"
    finally:
        db.close()

    # The same again in the other direction: kill the undo, then finish it.
    if not _kill_midway(workspace, database, "undo", lambda: len(list(workspace.glob("*.pdf"))) >= stop_after):
        pytest.skip("The undo finished before it could be killed")
    assert contents() == expected
    db = Database(database)
    try:
        history = HistoryRepository(db)
        history.recover_interrupted()
        result = resume_batch(batch.id, history)
        assert result.finished, result.messages
        assert contents() == expected and not documents.exists()
        assert history.get_batch(batch.id).status == "undone"
        assert all(op.undo_status == UNDO_DONE for op in history.list_operations(batch.id))
    finally:
        db.close()


def test_database_from_the_previous_version_is_upgraded_in_place(tmp_path: Path, workspace: Path) -> None:
    """Existing history, including unresolved moves, must survive the schema change."""
    import sqlite3

    from smart_file_organizer.database.migrations import MIGRATIONS

    source = make_file(workspace / "old.pdf")
    path = tmp_path / "v2.sqlite3"
    old = sqlite3.connect(path)
    for version, statements in MIGRATIONS[:2]:
        for statement in statements:
            old.execute(statement)
        old.execute(f"PRAGMA user_version = {version}")
    stats = source.lstat()
    old.execute(
        "INSERT INTO batches VALUES ('b', 'organize', 'w', ?, 0, 'running', 1, NULL, NULL, NULL)", (str(workspace),)
    )
    old.execute(
        "INSERT INTO operations (batch_id, op_type, source_path, destination_path, size_bytes, modified_ns, file_id,"
        " status, created_at) VALUES ('b', 'move', ?, ?, ?, ?, ?, 'pending', 1)",
        (
            str(source),
            str(workspace / "Documents" / "old.pdf"),
            stats.st_size,
            stats.st_mtime_ns,
            organizer.file_identity(stats, source),
        ),
    )
    old.commit()
    old.close()

    db = Database(path)
    try:
        history = HistoryRepository(db)
        assert history.recover_interrupted() == 1
        assert _moves(history, "b") == {"old.pdf": STATUS_INTERRUPTED}
        assert resume_batch("b", history).moved == 1
        assert (workspace / "Documents" / "old.pdf").exists()
    finally:
        db.close()
