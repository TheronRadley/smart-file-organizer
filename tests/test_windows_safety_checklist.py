"""Automated equivalents of docs/WINDOWS_SAFETY_CHECKLIST.md sections 1-8.

These run on every CI platform, including windows-latest, where junctions
and the packaged layout behave as they do on a real Windows desktop. Items
that still need physical hardware (a FAT32 USB stick, an SMB share) are
called out in the checklist document itself and are not claimed here.

Test names carry the checklist section number they cover.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from smart_file_organizer.core.classifier import Classifier
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import (
    OP_MOVE,
    STATUS_SUCCESS,
    ScanOptions,
)
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.resume import resume_batch
from smart_file_organizer.core.scanner import scan_folder
from smart_file_organizer.core.undo import UndoError, undo_batch
from smart_file_organizer.core.watcher import FolderWatcher, WatchConfig
from smart_file_organizer.database.db import Database

from .conftest import make_file, symlinks_supported


def _names_under(path: Path) -> list[str]:
    return sorted(p.name for p in path.rglob("*") if p.is_file()) if path.exists() else []


def _organize(workspace: Path, options: ScanOptions, classifier, history, **kwargs):
    plan = build_plan(scan_folder(workspace, options), classifier)
    return plan, execute_plan(plan, history=history, **kwargs)


# --- Section 1: stop during a scan / batch ---------------------------------


def test_checklist1_cancellation_stops_batch_between_files(
    workspace: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    for index in range(5):
        make_file(workspace / f"doc{index}.pdf", f"content-{index}".encode())
    cancel = threading.Event()

    def progress(done: int, total: int) -> None:
        if done == 1:
            cancel.set()

    plan = build_plan(scan_folder(workspace, options), classifier)
    outcome = execute_plan(plan, history=history, cancel_event=cancel, progress=progress)
    assert outcome.cancelled
    assert outcome.success_count == 1
    # Nothing after the stop point was started.
    assert len(_names_under(workspace / "Documents")) == 1
    assert len(list(workspace.glob("*.pdf"))) == 4


def test_checklist1_watcher_poll_with_cancel_set_moves_nothing(
    workspace: Path, options: ScanOptions, history: HistoryRepository
) -> None:
    make_file(workspace / "new.pdf", b"data")
    config = WatchConfig(
        organize_by="type",
        collision_strategy="rename",
        recursive=False,
        auto_apply=True,
        scan_options=options,
        stable_seconds=0,
        interval_seconds=1,
    )
    watcher = FolderWatcher(workspace, config, classifier=Classifier(), history=history)
    cancelled = threading.Event()
    cancelled.set()
    assert watcher.poll_once(cancelled) == []
    assert (workspace / "new.pdf").exists()
    assert not (workspace / "Documents").exists()


def test_checklist1_watcher_thread_stops_cleanly(
    workspace: Path, options: ScanOptions, history: HistoryRepository
) -> None:
    make_file(workspace / "new.pdf", b"data")
    config = WatchConfig(
        organize_by="type",
        collision_strategy="rename",
        recursive=False,
        auto_apply=True,
        scan_options=options,
        stable_seconds=0,
        interval_seconds=0.05,
    )
    watcher = FolderWatcher(workspace, config, classifier=Classifier(), history=history)
    watcher.start()
    try:
        deadline = time.time() + 15
        while time.time() < deadline and not (workspace / "Documents" / "new.pdf").exists():
            time.sleep(0.05)
        assert (workspace / "Documents" / "new.pdf").exists()
    finally:
        watcher.stop(timeout=10)
    assert not watcher.is_thread_alive
    assert watcher.status == "stopped"
    # After Stop, a new file is not moved by the stopped watcher.
    make_file(workspace / "later.pdf", b"data2")
    time.sleep(0.3)
    assert (workspace / "later.pdf").exists()
    assert not (workspace / "Documents" / "later.pdf").exists()


# --- Section 2: shutdown / crash during a move -------------------------------


_CRASH_CHILD = r"""
import os, sys, time
sys.path.insert(0, os.environ["SFO_TEST_SRC"])
from pathlib import Path
workspace = Path(sys.argv[1]); db_path = Path(sys.argv[2]); marker = Path(sys.argv[3])
from smart_file_organizer.core.classifier import Classifier
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import ScanOptions
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.scanner import scan_folder
from smart_file_organizer.database.db import Database
import smart_file_organizer.core.organizer as organizer

real_move = organizer.move_no_overwrite
calls = {"n": 0}
def slow_move(source, destination, expected_identity=None):
    calls["n"] += 1
    if calls["n"] == 2:
        marker.write_text("ready")
        time.sleep(300)
    return real_move(source, destination, expected_identity=expected_identity)
organizer.move_no_overwrite = slow_move

db = Database(db_path)
history = HistoryRepository(db)
options = ScanOptions(recursive=False)
plan = build_plan(scan_folder(workspace, options), Classifier())
execute_plan(plan, history=history)
"""


def test_checklist2_killed_mid_batch_loses_nothing_and_resumes(workspace: Path, tmp_path: Path) -> None:
    contents = {f"doc{index}.pdf": f"content-{index}".encode() for index in range(3)}
    for name, data in contents.items():
        make_file(workspace / name, data)
    db_path = tmp_path / "crash-history.sqlite3"
    marker = tmp_path / "child-ready.txt"
    src_dir = Path(__file__).resolve().parent.parent / "src"
    env = {**os.environ, "SFO_TEST_SRC": str(src_dir), "PYTHONPATH": str(src_dir)}
    child = subprocess.Popen(
        [sys.executable, "-c", _CRASH_CHILD, str(workspace), str(db_path), str(marker)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        deadline = time.time() + 60
        while time.time() < deadline and not marker.exists():
            if child.poll() is not None:
                break
            time.sleep(0.05)
        if not marker.exists():
            child.kill()
            _, err = child.communicate(timeout=30)
            pytest.fail(f"child never reached the blocked move; stderr:\n{err[-2000:]}")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=30)

    # Restart: interrupted recovery marks the in-flight move, loses nothing.
    db = Database(db_path)
    try:
        history = HistoryRepository(db)
        changed = history.recover_interrupted()
        assert changed >= 1
        batches = history.list_batches()
        assert batches and batches[0].status == "interrupted"
        batch_id = batches[0].id
        for name, data in contents.items():
            locations = [workspace / name, workspace / "Documents" / name]
            found = [p for p in locations if p.exists()]
            assert found, f"{name} is nowhere after the crash"
            assert found[0].read_bytes() == data

        result = resume_batch(batch_id, history)
        assert result.resolved >= 1
        operations = [op for op in history.list_operations(batch_id) if op.op_type == OP_MOVE]
        assert operations and all(op.status == STATUS_SUCCESS for op in operations)
        for operation in operations:
            dest = Path(operation.destination_path or "")
            assert dest.exists()
    finally:
        db.close()


# --- Section 3: occupied destinations ---------------------------------------


def test_checklist3_occupied_destination_is_renamed_or_skipped_never_overwritten(
    workspace: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    make_file(workspace / "report.pdf", b"incoming")
    make_file(workspace / "Documents" / "report.pdf", b"existing")
    _, outcome = _organize(workspace, options, classifier, history)
    assert outcome.success_count == 1
    assert (workspace / "Documents" / "report.pdf").read_bytes() == b"existing"
    assert (workspace / "Documents" / "report (2).pdf").read_bytes() == b"incoming"


def test_checklist3_occupied_destination_with_skip_leaves_source_in_place(
    workspace: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    from smart_file_organizer.config import COLLISION_SKIP
    from smart_file_organizer.core.organizer import build_plan as bp

    make_file(workspace / "report.pdf", b"incoming")
    make_file(workspace / "Documents" / "report.pdf", b"existing")
    plan = bp(scan_folder(workspace, options), classifier, collision_strategy=COLLISION_SKIP)
    outcome = execute_plan(plan, history=history)
    assert outcome.success_count == 0
    assert outcome.skipped_count >= 1
    assert (workspace / "report.pdf").read_bytes() == b"incoming"
    assert (workspace / "Documents" / "report.pdf").read_bytes() == b"existing"


# --- Section 4: junctions and symbolic links ---------------------------------


def test_checklist4_symlink_file_and_dir_are_never_followed(
    workspace: Path, tmp_path: Path, recursive_options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    if not symlinks_supported(tmp_path):
        pytest.skip("symlinks unavailable")
    outside = tmp_path / "outside"
    make_file(outside / "private.pdf", b"private")
    make_file(workspace / "real.pdf", b"real")
    os.symlink(outside / "private.pdf", workspace / "linked_file.pdf")
    os.symlink(outside, workspace / "linked_dir", target_is_directory=True)

    scan = scan_folder(workspace, recursive_options)
    assert scan.skipped_links == 2
    assert {entry.name for entry in scan.entries} == {"real.pdf"}
    _, outcome = _organize(workspace, recursive_options, classifier, history)
    assert outcome.success_count == 1
    assert (outside / "private.pdf").read_bytes() == b"private"
    assert _names_under(outside) == ["private.pdf"]


def test_checklist4_destination_folder_as_link_is_refused(
    workspace: Path, tmp_path: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    if not symlinks_supported(tmp_path):
        pytest.skip("symlinks unavailable")
    outside = tmp_path / "outside-target"
    outside.mkdir()
    make_file(workspace / "report.pdf", b"data")
    os.symlink(outside, workspace / "Documents", target_is_directory=True)

    _, outcome = _organize(workspace, options, classifier, history)
    assert outcome.success_count == 0
    assert (workspace / "report.pdf").exists()
    assert _names_under(outside) == []


def test_checklist4_junction_is_never_followed(
    workspace: Path, tmp_path: Path, recursive_options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    if os.name != "nt":
        pytest.skip("junctions are Windows-only; symlink coverage above applies elsewhere")
    outside = tmp_path / "junction-target"
    make_file(outside / "private.pdf", b"private")
    make_file(workspace / "real.pdf", b"real")
    link = workspace / "junction"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if created.returncode != 0:
        pytest.skip(f"could not create a junction here: {created.stdout} {created.stderr}")

    scan = scan_folder(workspace, recursive_options)
    assert {entry.name for entry in scan.entries} == {"real.pdf"}
    assert scan.skipped_links >= 1
    _, outcome = _organize(workspace, recursive_options, classifier, history)
    assert outcome.success_count == 1
    assert (outside / "private.pdf").read_bytes() == b"private"
    assert _names_under(outside) == ["private.pdf"]


# --- Section 5: unusual names, empty and very large files --------------------


def test_checklist5_unusual_names_move_intact_or_are_not_creatable(
    workspace: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    candidates = [
        "file with spaces.txt",
        "café ☃ résumé.pdf",
        "report 📄.pdf",
        "a" * 200 + ".txt",
        "many.dots.in.name.tar.gz",
    ]
    if os.name != "nt":
        # Windows itself normalizes trailing dots/spaces away and reserves
        # device names such as CON/NUL, so distinct files with those names
        # cannot exist there to be scanned; POSIX stores them verbatim.
        candidates += ["trailing dot.", "trailing space ", "CON.txt", "NUL", "AUX.txt"]
    created: dict[str, bytes] = {}
    for name in candidates:
        try:
            make_file(workspace / name, b"data-" + name.encode()[:8])
        except OSError:
            continue  # the OS itself refuses this name; the app can never see it
        created[name] = (workspace / name).read_bytes()
    assert "file with spaces.txt" in created, "baseline case must be creatable here"

    _, outcome = _organize(workspace, options, classifier, history)
    assert outcome.failed_count == 0
    for name, data in created.items():
        found = [p for p in workspace.rglob("*") if p.is_file() and p.name == name]
        assert len(found) == 1, f"{name!r} expected exactly once, found {found}"
        assert found[0].read_bytes() == data
        assert found[0].name == name  # never silently truncated or renamed


def test_checklist5_empty_and_sparse_over_4gb_files_move_intact(
    workspace: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    make_file(workspace / "empty.txt", b"")
    big = workspace / "big.bin"
    size = 4 * 1024**3 + 12345
    try:
        with open(big, "wb") as handle:
            handle.write(b"head")
            handle.seek(size - 4)
            handle.write(b"tail")
            handle.truncate(size)
    except OSError as exc:
        pytest.skip(f"sparse large file not supported here: {exc}")
    _, outcome = _organize(workspace, options, classifier, history)
    assert outcome.success_count == 2
    assert (workspace / "Documents" / "empty.txt").stat().st_size == 0
    moved = workspace / "Other" / "big.bin"
    assert moved.stat().st_size == size
    with open(moved, "rb") as handle:
        assert handle.read(4) == b"head"
        handle.seek(size - 4)
        assert handle.read(4) == b"tail"


def test_checklist5_near_limit_path_moves_intact(
    workspace: Path, recursive_options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    # Build nested folders until the full path is near (but under) common limits.
    current = workspace
    while len(str(current)) < 200:
        current = current / ("d" * 40)
    try:
        target = make_file(current / "deep.txt", b"deep")
    except OSError:
        pytest.skip("this OS/user path cannot get near the length limit in a test")
    _, outcome = _organize(workspace, recursive_options, classifier, history)
    assert outcome.failed_count == 0
    assert outcome.success_count == 1
    destinations = [p for p in workspace.rglob("deep.txt")]
    assert len(destinations) == 1
    assert destinations[0].read_bytes() == b"deep"
    assert target != destinations[0] or destinations[0].parent.name == "Other"


# --- Section 7: recovery from History ----------------------------------------


def test_checklist7_undo_refuses_changed_file_then_completes_after_fix(
    workspace: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    make_file(workspace / "a.pdf", b"aaaa")
    make_file(workspace / "b.pdf", b"bbbb")
    _, outcome = _organize(workspace, options, classifier, history)
    assert outcome.success_count == 2

    victim = workspace / "Documents" / "a.pdf"
    original_stats = os.lstat(victim)
    victim.write_bytes(b"changed!")  # different size: undo must refuse everything
    with pytest.raises(UndoError, match="cannot be restored"):
        undo_batch(outcome.batch_id, history)
    assert (workspace / "Documents" / "b.pdf").exists()
    assert not (workspace / "a.pdf").exists()

    victim.write_bytes(b"aaaa")
    os.utime(victim, ns=(original_stats.st_atime_ns, original_stats.st_mtime_ns))
    result = undo_batch(outcome.batch_id, history)
    assert result.restored == 2
    assert (workspace / "a.pdf").read_bytes() == b"aaaa"
    assert (workspace / "b.pdf").read_bytes() == b"bbbb"


def test_checklist7_partially_undone_batch_completes_on_second_run(
    workspace: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    make_file(workspace / "a.pdf", b"aaaa")
    make_file(workspace / "b.pdf", b"bbbb")
    _, outcome = _organize(workspace, options, classifier, history)
    assert outcome.success_count == 2

    cancel = threading.Event()
    real_set_result = history.set_undo_result

    def set_result_then_cancel(operation_id, undo_status, error=None):
        real_set_result(operation_id, undo_status, error)
        if undo_status == "undone":
            cancel.set()

    history.set_undo_result = set_result_then_cancel  # type: ignore[method-assign]
    try:
        first = undo_batch(outcome.batch_id, history, cancel_event=cancel)
    finally:
        history.set_undo_result = real_set_result  # type: ignore[method-assign]
    assert first.restored == 1
    assert history.get_batch(outcome.batch_id).status == "undo_partial"

    second = undo_batch(outcome.batch_id, history)
    assert second.restored == 1
    assert (workspace / "a.pdf").exists() and (workspace / "b.pdf").exists()
    assert history.get_batch(outcome.batch_id).status == "undone"


def test_checklist7_exports_round_trip_non_ascii_paths(
    workspace: Path, tmp_path: Path, options: ScanOptions, classifier, history: HistoryRepository
) -> None:
    from smart_file_organizer.core.export import history_export, write_export

    make_file(workspace / "café ☃.pdf", b"data")
    _, outcome = _organize(workspace, options, classifier, history)
    assert outcome.success_count == 1

    export = history_export(history)
    csv_path = write_export(export, tmp_path / "history.csv")
    json_path = write_export(export, tmp_path / "history.json")
    csv_text = csv_path.read_text(encoding="utf-8-sig")
    json_text = json_path.read_text(encoding="utf-8")
    assert "café ☃.pdf" in csv_text
    assert "café ☃.pdf" in json_text
    assert json_text.count("café ☃.pdf") >= 1
    assert export.summary["operations"] >= 1
