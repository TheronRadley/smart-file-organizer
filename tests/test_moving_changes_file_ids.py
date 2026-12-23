"""FAT32 and exFAT derive a file's ID from its directory entry, so every move changes it.

Undo and recovery must work there, without weakening the ID check on volumes where
an ID that differs means another file. The real volumes are in test_windows_checklist.py.
"""

from __future__ import annotations

import os
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from smart_file_organizer.core import fileops, hashing, organizer, recovery, resume, scanner
from smart_file_organizer.core import undo as undo_module
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import OP_MOVE, STATUS_SUCCESS, OperationRecord, ScanOptions
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.resume import resume_batch
from smart_file_organizer.core.scanner import scan_folder
from smart_file_organizer.core.undo import UndoError, undo_batch

from .conftest import make_file


class Crash(BaseException):
    """Stands in for the process dying: nothing in the app catches it."""


def _location_id(stats: os.stat_result, path: Path | str | None = None) -> str:
    assert path is not None
    if not stats.st_ino:  # A Windows directory listing leaves the ID out.
        stats = os.lstat(path)
    folder = zlib.crc32(os.fsencode(os.path.normcase(os.path.dirname(os.path.abspath(path)))))
    return f"{stats.st_dev}:{folder}-{stats.st_ino}"


@pytest.fixture
def fat(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (scanner, fileops, hashing, organizer, undo_module, recovery, resume):
        monkeypatch.setattr(module, "file_identity", _location_id)
    for module in (fileops, recovery):
        monkeypatch.setattr(module, "file_ids_follow_location", lambda path: True)


def _organize(root: Path, history: HistoryRepository, *, verify: bool = False) -> str:
    for index in range(3):
        make_file(root / f"file{index}.pdf", f"content {index}".encode())
    return _apply(root, history, verify=verify)


def _apply(root: Path, history: HistoryRepository, *, verify: bool = False) -> str:
    plan = build_plan(scan_folder(root, ScanOptions()), organizer.Classifier())
    execute_plan(plan, history=history, verify_content=verify)
    return history.list_batches()[0].id


@contextmanager
def _crash_after(module, monkeypatch: pytest.MonkeyPatch, name: str) -> Iterator[None]:
    """Let ``name`` move, then end the process before the outcome is written."""
    real_move = module.move_no_overwrite

    def move(source: Path, destination: Path, **kwargs) -> str | None:
        moved_file_id = real_move(source, destination, **kwargs)
        if source.name == name:
            raise Crash
        return moved_file_id

    with monkeypatch.context() as patch, pytest.raises(Crash):
        patch.setattr(module, "move_no_overwrite", move)
        yield


def _moves(history: HistoryRepository, batch_id: str) -> list[OperationRecord]:
    return [op for op in history.list_operations(batch_id) if op.op_type == OP_MOVE]


def _names(root: Path) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))


ORIGINAL = ["file0.pdf", "file1.pdf", "file2.pdf"]
ORGANIZED = ["Documents", *(f"Documents/{name}" for name in ORIGINAL)]


def test_undo_works_where_moving_changes_the_id(fat: None, workspace: Path, history: HistoryRepository) -> None:
    batch_id = _organize(workspace, history)
    assert all(op.moved_file_id and op.moved_file_id != op.file_id for op in _moves(history, batch_id))
    assert _names(workspace) == ORGANIZED
    assert undo_batch(batch_id, history).fully_reversed
    assert _names(workspace) == ORIGINAL


def test_undo_still_refuses_another_file_with_the_same_size_and_time(
    fat: None, workspace: Path, history: HistoryRepository
) -> None:
    batch_id = _organize(workspace, history)
    target = workspace / "Documents" / "file1.pdf"
    stats = target.stat()
    replacement = make_file(workspace / "Documents" / "new.pdf", b"CONTENT 1")
    os.utime(replacement, ns=(stats.st_mtime_ns, stats.st_mtime_ns))
    os.replace(replacement, target)
    with pytest.raises(UndoError, match="different file"):
        undo_batch(batch_id, history)
    assert _names(workspace) == ORGANIZED


@pytest.mark.parametrize("verify", [False, True])
def test_a_move_that_was_never_recorded_is_found_and_undone(
    fat: None, workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch, verify: bool
) -> None:
    with _crash_after(organizer, monkeypatch, "file1.pdf"):
        _organize(workspace, history, verify=verify)
    history.recover_interrupted()
    batch_id = history.list_batches()[0].id
    result = resume_batch(batch_id, history, verify_content=verify)
    assert result.finished and (result.recorded, result.moved) == (1, 1), result
    assert _names(workspace) == ORGANIZED
    assert undo_batch(batch_id, history).fully_reversed
    assert _names(workspace) == ORIGINAL


def test_recorded_content_decides_when_the_id_was_lost(
    fat: None, workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _crash_after(organizer, monkeypatch, "file1.pdf"):
        _organize(workspace, history, verify=True)
    history.recover_interrupted()
    target = workspace / "Documents" / "file1.pdf"
    stats = target.stat()
    target.write_bytes(b"CONTENT 1")  # Same size, and then the same time.
    os.utime(target, ns=(stats.st_mtime_ns, stats.st_mtime_ns))
    result = resume_batch(history.list_batches()[0].id, history, verify_content=True)
    assert result.manual == 1 and result.recorded == 0, result
    assert target.read_bytes() == b"CONTENT 1"


def test_a_restore_that_was_never_recorded_does_not_block_the_rest(
    fat: None, workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id = _organize(workspace, history)
    with _crash_after(undo_module, monkeypatch, "file1.pdf"):
        undo_batch(batch_id, history)
    history.recover_interrupted()
    result = resume_batch(batch_id, history)
    assert result.finished and result.recorded == 1, result
    assert _names(workspace) == ORIGINAL
    assert history.get_batch(batch_id).status == "undone"


def test_a_changed_id_is_not_adopted_where_ids_are_stable(
    fat: None, workspace: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There, it can only be a file that another program put in place of the moved one."""
    for module in (fileops, recovery):
        monkeypatch.setattr(module, "file_ids_follow_location", lambda path: False)
    batch_id = _organize(workspace, history)
    assert all(op.status == STATUS_SUCCESS and op.moved_file_id is None for op in _moves(history, batch_id))
    with pytest.raises(UndoError, match="different file"):
        undo_batch(batch_id, history)
    assert _names(workspace) == ORGANIZED
