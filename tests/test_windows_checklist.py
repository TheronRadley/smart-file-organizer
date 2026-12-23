"""Automated run of docs/WINDOWS_SAFETY_CHECKLIST.md on a real Windows machine.

Real locks, junctions, symbolic links, device names, FAT32/exFAT volumes and an
SMB share, instead of the fixtures the rest of the suite uses. Each test names the
checklist section it covers; scripts/windows_checklist.py turns the outcomes into
a dated record.

Volume checks need scratch volumes from scripts/checklist_volumes.ps1. Without
them they skip, unless ``SFO_REQUIRE_CHECKLIST=1`` insists that nothing is skipped.
"""

from __future__ import annotations

import contextlib
import csv
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from smart_file_organizer.config import COLLISION_RENAME, COLLISION_SKIP, DATABASE_FILE_NAME, Settings
from smart_file_organizer.core import organizer
from smart_file_organizer.core.classifier import Classifier
from smart_file_organizer.core.export import ExportError, history_export, write_export
from smart_file_organizer.core.fileops import move_no_overwrite
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import OP_MOVE, STATUS_FAILED, STATUS_SKIPPED, STATUS_SUCCESS, ScanOptions
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.resume import resume_batch
from smart_file_organizer.core.scanner import file_identity, scan_folder
from smart_file_organizer.core.undo import UndoError, undo_batch
from smart_file_organizer.core.watcher import WATCHER_STOPPED, WATCHER_STOPPING, FolderWatcher, WatchConfig
from smart_file_organizer.database.db import Database

from .conftest import make_file, wait_until_idle

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Checks real Windows behavior")
REQUIRED = os.environ.get("SFO_REQUIRE_CHECKLIST") == "1"
VOLUMES = {"FAT32": "SFO_CHECKLIST_FAT32", "exFAT": "SFO_CHECKLIST_EXFAT", "SMB share": "SFO_CHECKLIST_SMB"}


def _plan(root: Path, *, collision: str = COLLISION_RENAME, recursive: bool = False):
    return build_plan(scan_folder(root, ScanOptions(recursive=recursive)), Classifier(), collision_strategy=collision)


def _verbatim(path: Path) -> str:
    r"""The ``\\?\`` form, which Windows uses exactly as written."""
    text = os.path.abspath(path.parent).rstrip("\\") + "\\" + path.name  # A drive or share root already ends in one.
    return "\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text


def _write_verbatim(path: Path, content: bytes, mtime: int | None = None) -> None:
    with open(_verbatim(path), "wb") as handle:
        handle.write(content)
    if mtime is not None:
        os.utime(_verbatim(path), (mtime, mtime))


def _every_file(root: Path) -> dict[str, bytes]:
    """Relative path and content of every file, read verbatim so no name is normalised away."""

    def fail(error: OSError) -> None:
        raise error

    base = _verbatim(root)
    files: dict[str, bytes] = {}
    for folder, _dirs, names in os.walk(base, onerror=fail):
        for name in names:
            path = f"{folder}\\{name}"
            with open(path, "rb") as handle:
                files[path[len(base) + 1 :]] = handle.read()
    return files


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Hold the file open with no sharing at all, as some editors and scanners do."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateFileW(str(path), 0xC0000000, 0, None, 3, 0, None)  # read+write, no sharing, open existing
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        with pytest.raises(PermissionError):
            path.read_bytes()
        yield
    finally:
        kernel32.CloseHandle(handle)


def _reasons(outcome) -> list[str]:
    return [item.reason for item in outcome.outcomes if item.reason]


# ----- 1. Stop during a scan ------------------------------------------------


@pytest.mark.checklist("1", "Stop during a scan of 20,000 files, ten times: it stops alone, with no second watcher")
def test_stop_while_scanning(workspace: Path, history: HistoryRepository) -> None:
    for index in range(20_000):
        (workspace / f"file{index}.txt").touch()
    settings = Settings(watch_auto_apply=True, watch_interval_seconds=1)
    watcher = FolderWatcher(workspace, WatchConfig.from_settings(settings), classifier=Classifier(), history=history)
    caught_stopping = 0
    for _round in range(10):
        assert watcher.start()
        time.sleep(0.1)  # A scan of this many files takes far longer.
        watcher.request_stop()
        if watcher.status == WATCHER_STOPPING:
            caught_stopping += 1
            assert not watcher.start(), "Start must not create a second watcher while stopping"
        watchers = [thread for thread in threading.enumerate() if thread.name == f"watch-{workspace.name}"]
        assert len(watchers) <= 1
        requested = time.monotonic()
        while not watcher.wait_stopped(5):
            frame = sys._current_frames().get(watchers[0].ident or 0) if watchers else None
            where = "".join(traceback.format_stack(frame)[-6:]) if frame else "no thread"
            assert time.monotonic() - requested < 30, f"still stopping in round {_round}: {watcher.events[-3:]} {where}"
        assert watcher.status == WATCHER_STOPPED
    assert caught_stopping >= 5, "the stop was not issued during a scan"
    assert history.count_batches() == 0
    assert len(list(workspace.iterdir())) == 20_000 and not (workspace / "Documents").exists()


@pytest.mark.checklist("1", "The window stays responsive while monitoring starts, scans and stops")
def test_window_stays_responsive_while_scanning(app, workspace: Path) -> None:
    for index in range(10_000):
        (workspace / f"file{index}.txt").touch()
    app.ctx.settings.watch_folders = [str(workspace)]
    app.show_page("automation")
    page = app.page("automation")
    app.update()
    longest = 0.0

    def pump(seconds: float) -> None:
        nonlocal longest
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            before = time.monotonic()
            app.update()
            longest = max(longest, time.monotonic() - before)
            time.sleep(0.005)

    page._start()
    pump(1.0)
    page._stop()
    deadline = time.monotonic() + 60
    while not app.ctx.watches.all_stopped():
        assert time.monotonic() < deadline
        pump(0.1)
    page.refresh()
    assert longest < 1.0, f"the window froze for {longest:.2f} s"


# ----- 2. Shutdown during a move --------------------------------------------


@pytest.mark.checklist(
    "2", "Closing the window during a batch cancels it, keeps every file in one place, and Resume works"
)
def test_close_during_a_batch(app, workspace: Path) -> None:
    from tkinter import TclError

    names = {f"file{index}.pdf" for index in range(1500)}
    for name in names:
        make_file(workspace / name, name.encode())
    scan = scan_folder(workspace, ScanOptions(), app.ctx.classifier)
    app.ctx.last_scan, app.ctx.last_plan = scan, build_plan(scan, app.ctx.classifier)
    app.show_page("organize")
    app.update()
    page = app.page("organize")
    page._plan_table.select_rows([iid for iid, _ in page._plan_table.items()])
    app.update()
    page._apply()
    documents = workspace / "Documents"
    deadline = time.monotonic() + 60
    while not documents.is_dir() or not any(documents.iterdir()):
        assert time.monotonic() < deadline
        time.sleep(0.001)
    app.on_close()
    assert "still running" in app.questions[-1]
    with contextlib.suppress(TclError):  # The window is destroyed once the worker has finished.
        while time.monotonic() < deadline:
            app.update()

    here, there = {path.name for path in workspace.glob("*.pdf")}, {path.name for path in documents.iterdir()}
    assert not here & there and here | there == names
    database = Database(app.ctx.data_dir / DATABASE_FILE_NAME)
    try:
        history = HistoryRepository(database)
        assert history.recover_interrupted() == 0, "a cooperative close must leave nothing unrecorded"
        (batch,) = history.list_batches()
        assert batch.status == "cancelled" and batch.planned_count == len(here) > 0
        assert resume_batch(batch.id, history).finished
        assert {path.name for path in documents.iterdir()} == names
    finally:
        database.close()


# ----- 3. Occupied destinations ---------------------------------------------


@pytest.mark.checklist("3", "A locked file with the same name is untouched; the new one is renamed or skipped by rule")
@pytest.mark.parametrize("collision", [COLLISION_RENAME, COLLISION_SKIP])
def test_locked_destination(workspace: Path, history: HistoryRepository, collision: str) -> None:
    incoming = make_file(workspace / "report.pdf", b"incoming")
    occupied = make_file(workspace / "Documents" / "report.pdf", b"open in an editor")
    with _locked(occupied):
        outcome = execute_plan(_plan(workspace, collision=collision), history=history)
    assert occupied.read_bytes() == b"open in an editor"
    if collision == COLLISION_RENAME:
        assert outcome.success_count == 1 and not incoming.exists()
        assert (workspace / "Documents" / "report (2).pdf").read_bytes() == b"incoming"
    else:
        assert outcome.skipped_count == 1 and incoming.read_bytes() == b"incoming"


@pytest.mark.checklist("3", "A locked source stays put with a clear reason, and Resume moves it once it is released")
@pytest.mark.parametrize("verify", [False, True])
def test_locked_source(workspace: Path, history: HistoryRepository, verify: bool) -> None:
    source = make_file(workspace / "report.pdf", b"open in an editor")
    plan = _plan(workspace)
    with _locked(source):
        outcome = execute_plan(plan, history=history, verify_content=verify)
        assert outcome.failed_count == 1 and "in use by another program" in _reasons(outcome)[0].lower()
        assert resume_batch(outcome.batch_id, history, verify_content=verify).failed == 1
    assert source.read_bytes() == b"open in an editor"
    assert resume_batch(outcome.batch_id, history, verify_content=verify).moved == 1
    assert (workspace / "Documents" / "report.pdf").read_bytes() == b"open in an editor"


# ----- 4. Junctions and symbolic links --------------------------------------


def _junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


@pytest.mark.checklist("4", "Junctions and symbolic links inside the folder are counted, never followed")
def test_links_are_not_followed(tmp_path: Path, workspace: Path, history: HistoryRepository) -> None:
    outside = tmp_path / "outside"
    make_file(outside / "private.pdf", b"private")
    before = _every_file(outside)
    _junction(workspace / "junction", outside)
    os.symlink(outside / "private.pdf", workspace / "link.pdf")
    os.symlink(outside, workspace / "folder-link", target_is_directory=True)
    make_file(workspace / "own.pdf", b"own")

    scan = scan_folder(workspace, ScanOptions(recursive=True))
    assert scan.skipped_links == 3 and [entry.name for entry in scan.entries] == ["own.pdf"]
    assert execute_plan(build_plan(scan, Classifier()), history=history).success_count == 1
    assert _every_file(outside) == before
    assert os.path.islink(workspace / "link.pdf") and os.path.isjunction(workspace / "junction")


@pytest.mark.checklist("4", "A category folder that is a junction is refused, before and after approval")
@pytest.mark.parametrize("after_approval", [False, True])
def test_category_folder_is_a_junction(
    tmp_path: Path, workspace: Path, history: HistoryRepository, after_approval: bool
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    source = make_file(workspace / "report.pdf", b"content")
    if not after_approval:
        _junction(workspace / "Documents", outside)
    plan = _plan(workspace)
    if after_approval:
        _junction(workspace / "Documents", outside)
    outcome = execute_plan(plan, history=history)
    reasons = [*_reasons(outcome), *(op.reason for op in plan.operations if op.reason)]
    assert outcome.success_count == 0 and any("link" in reason.lower() for reason in reasons), reasons
    assert source.read_bytes() == b"content" and list(outside.iterdir()) == []


# ----- 5. Unusual file names ------------------------------------------------


@pytest.fixture
def short_folder() -> Iterator[Path]:
    """Close to the drive root, to leave room for a 200-character name inside the 260-character path limit."""
    with TemporaryDirectory(prefix="sfo-", dir=Path.home()) as folder:
        yield Path(folder)


@pytest.mark.checklist("5", "Spaces, Unicode, emoji and 200+ character names move intact and undo intact")
def test_unusual_names(short_folder: Path, history: HistoryRepository) -> None:
    workspace = short_folder
    names = [
        "with  two spaces.pdf",
        " leading space.pdf",
        "Résumé – final (été).pdf",
        "Re\u0301sume\u0301 decomposed.pdf",
        "报告.pdf",
        "تقرير.pdf",
        "🗂️ emoji 👩‍👩‍👧.pdf",
        "many.dots.in.name.pdf",
        "%TEMP% & ^caret [x] 'quote'.pdf",
        f"{'long' * 50}.pdf",
        "UPPER.PDF",
    ]
    for name in names:
        make_file(workspace / name, name.encode())
    outcome = execute_plan(_plan(workspace), history=history, verify_content=True)
    assert outcome.success_count == len(names), _reasons(outcome)
    assert _every_file(workspace / "Documents") == {name: name.encode() for name in names}
    assert undo_batch(outcome.batch_id, history).fully_reversed
    assert _every_file(workspace) == {name: name.encode() for name in names}


@pytest.mark.checklist("5", "Trailing dots or spaces and device names are reported, and never mistaken for a neighbour")
def test_names_windows_rewrites(workspace: Path, history: HistoryRepository) -> None:
    mtime = 1_700_000_000
    _write_verbatim(workspace / "report.pdf", b"the real one", mtime)
    # Same size and time as its neighbour, so only the name can tell them apart.
    _write_verbatim(workspace / "report.pdf.", b"trailing dot", mtime)
    _write_verbatim(workspace / "notes.txt ", b"trailing space", mtime)
    devices = ["CON.txt", "NUL", "aux.pdf", "COM1.log"]
    for name in devices:
        _write_verbatim(workspace / name, name.encode(), mtime)

    scan = scan_folder(workspace, ScanOptions())
    assert [entry.name for entry in scan.entries] == ["report.pdf"]
    reported = {Path(issue.path).name: issue.message for issue in scan.issues}
    assert len(reported) == 6 and all("reserved" in m or "end of this name" in m for m in reported.values()), reported
    assert execute_plan(build_plan(scan, Classifier()), history=history).success_count == 1
    files = _every_file(workspace)
    assert files.pop("Documents\\report.pdf") == b"the real one"
    assert files == {
        "report.pdf.": b"trailing dot",
        "notes.txt ": b"trailing space",
        **{name: name.encode() for name in devices},
    }


@pytest.mark.checklist("5", "A destination beyond the path limit is refused with a reason and the file stays")
def test_path_limit(workspace: Path, history: HistoryRepository) -> None:
    folder = workspace / ("d" * (225 - len(str(workspace))))
    folder.mkdir()
    name = "n" * (254 - len(str(folder)) - len("\\.pdf")) + ".pdf"
    source = make_file(folder / name, b"content")
    assert len(str(source)) < 260 <= len(str(folder / "Documents" / name))
    outcome = execute_plan(_plan(folder), history=history)
    if outcome.success_count:  # This machine opted in to long paths.
        assert _every_file(folder) == {f"Documents\\{name}": b"content"}
    else:
        assert "too long" in _reasons(outcome)[0], _reasons(outcome)
        assert source.read_bytes() == b"content"


# ----- 6. Removable and network volumes -------------------------------------


@pytest.fixture(params=list(VOLUMES))
def volume(request: pytest.FixtureRequest) -> Path:
    base = os.environ.get(VOLUMES[request.param])
    if not base:
        message = f"No scratch {request.param} volume; run scripts/checklist_volumes.ps1 first"
        pytest.fail(message) if REQUIRED else pytest.skip(message)
    root = Path(base) / f"sfo-{time.time_ns()}"
    root.mkdir()
    return root


@pytest.mark.checklist("6", "Organize, verify and undo on FAT32, exFAT and an SMB share; nothing is overwritten")
def test_organize_on_volume(volume: Path, history: HistoryRepository) -> None:
    make_file(volume / "report.pdf", b"incoming")
    make_file(volume / "photo.jpg", b"photo")
    occupied = make_file(volume / "Documents" / "report.pdf", b"already here")
    source = volume / "photo.jpg"
    identity = file_identity(source.lstat(), source)
    outcome = execute_plan(_plan(volume), history=history, verify_content=True)
    moved = volume / "Images" / "photo.jpg"
    detail = f"{_reasons(outcome)}; id before {identity}, after {file_identity(moved.lstat(), moved)}"
    assert outcome.success_count == 2, detail
    assert all(item.content_verified for item in outcome.outcomes), detail
    assert occupied.read_bytes() == b"already here"
    assert (volume / "Documents" / "report (2).pdf").read_bytes() == b"incoming"
    try:
        undo = undo_batch(outcome.batch_id, history)
    except UndoError as exc:
        raise AssertionError(f"{exc}; {detail}") from exc
    assert undo.fully_reversed, undo.messages
    assert _every_file(volume) == {
        "report.pdf": b"incoming",
        "photo.jpg": b"photo",
        "Documents\\report.pdf": b"already here",
    }


@pytest.mark.checklist("6", "A report can be exported to FAT32, exFAT and SMB, and replaced only when that is approved")
def test_export_to_volume(volume: Path, history: HistoryRepository) -> None:
    make_file(volume / "photo.jpg", b"photo")
    execute_plan(_plan(volume), history=history)
    report = volume / "history.csv"
    write_export(history_export(history), report)
    first = report.read_bytes()
    with pytest.raises(ExportError, match="already exists"):
        write_export(history_export(history), report)
    assert b"photo.jpg" in first and report.read_bytes() == first
    write_export(history_export(history), report, overwrite=True)
    assert sorted(path.name for path in volume.iterdir()) == ["Images", "history.csv"]


@pytest.mark.checklist("6", "The rename itself refuses an occupied name on FAT32, exFAT and SMB, changing neither file")
def test_volume_never_overwrites(volume: Path) -> None:
    source, target = make_file(volume / "a.bin", b"source"), make_file(volume / "b.bin", b"target")
    with pytest.raises(FileExistsError):
        move_no_overwrite(source, target)
    assert source.read_bytes() == b"source" and target.read_bytes() == b"target"


@pytest.mark.checklist("6", "A batch interrupted on FAT32, exFAT or SMB can be resumed and then undone")
@pytest.mark.parametrize("verify", [False, True], ids=["metadata", "sha256"])
@pytest.mark.parametrize("after_move", [False, True], ids=["before-rename", "after-rename"])
def test_resume_on_volume(
    volume: Path, history: HistoryRepository, monkeypatch: pytest.MonkeyPatch, after_move: bool, verify: bool
) -> None:
    expected = {f"file{index}.pdf": f"content {index}".encode() for index in range(3)}
    for name, content in expected.items():
        make_file(volume / name, content)

    class Crash(BaseException):
        pass

    real_move = organizer.move_no_overwrite

    def move(source: Path, destination: Path, **kwargs) -> str | None:
        if source.name == "file1.pdf":
            if after_move:
                real_move(source, destination, **kwargs)
            raise Crash
        return real_move(source, destination, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(organizer, "move_no_overwrite", move)
        with pytest.raises(Crash):
            execute_plan(_plan(volume), history=history, verify_content=verify)
    history.recover_interrupted()
    batch_id = history.list_batches()[0].id
    result = resume_batch(batch_id, history, verify_content=verify)
    assert result.finished, result
    assert _every_file(volume) == {f"Documents\\{name}": content for name, content in expected.items()}
    assert undo_batch(batch_id, history).fully_reversed
    assert _every_file(volume) == expected and not (volume / "Documents").exists()


@pytest.mark.checklist("6", "A move to another drive is refused; there is no copy-and-delete fallback")
def test_no_cross_volume_fallback(tmp_path: Path, volume: Path) -> None:
    source = make_file(tmp_path / "a.bin", b"content")
    with pytest.raises(OSError):
        move_no_overwrite(source, volume / "a.bin")
    assert source.read_bytes() == b"content" and list(volume.iterdir()) == []


@pytest.mark.checklist(
    "6", "A batch on a FAT32 or exFAT drive can be undone after unplugging the drive and returning it"
)
@pytest.mark.parametrize("name", ["FAT32", "exFAT"])
def test_undo_after_unplugging(name: str, tmp_path: Path, history: HistoryRepository) -> None:
    base, disk = os.environ.get(VOLUMES[name]), os.environ.get(f"{VOLUMES[name]}_DISK")
    if not base or not disk:
        message = f"No scratch {name} disk image; run scripts/checklist_volumes.ps1 first"
        pytest.fail(message) if REQUIRED else pytest.skip(message)
    root = Path(base) / f"sfo-{time.time_ns()}"
    for index in range(3):
        make_file(root / f"file{index}.pdf", f"content {index}".encode())
    batch_id = execute_plan(_plan(root), history=history).batch_id

    def diskpart(*commands: str) -> None:
        script = tmp_path / "diskpart.txt"
        script.write_text("\n".join([f'select vdisk file="{disk}"', *commands]), encoding="ascii")
        subprocess.run(["diskpart", "/s", str(script)], check=True, capture_output=True, timeout=60)

    def wait_until(present: bool) -> None:
        deadline = time.monotonic() + 30
        while root.is_dir() != present:
            assert time.monotonic() < deadline, f"{base} did not {'return' if present else 'go away'}"
            time.sleep(0.2)

    diskpart("detach vdisk")
    wait_until(False)
    try:
        with pytest.raises(UndoError, match="could not be verified"):
            undo_batch(batch_id, history)
    finally:
        diskpart("attach vdisk")
    wait_until(True)
    assert undo_batch(batch_id, history).fully_reversed
    assert _every_file(root) == {f"file{index}.pdf": f"content {index}".encode() for index in range(3)}


# ----- 7. Recovery from History ---------------------------------------------


@pytest.mark.checklist("7", "Undo reverses a batch, refuses changed files, and retries after a lock is released")
def test_undo_with_locks_and_changes(workspace: Path, history: HistoryRepository) -> None:
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        make_file(workspace / name, name.encode())
    outcome = execute_plan(_plan(workspace), history=history)
    documents = workspace / "Documents"
    with _locked(documents / "b.pdf"):
        partial = undo_batch(outcome.batch_id, history)
    assert partial.restored == 2 and partial.failed == 1, partial
    assert any("In use by another program" in message for message in partial.messages), partial.messages
    assert history.get_batch(outcome.batch_id).status == "undo_partial"
    assert undo_batch(outcome.batch_id, history).restored == 1
    assert _every_file(workspace) == {name: name.encode() for name in ("a.pdf", "b.pdf", "c.pdf")}
    assert not documents.exists() and history.get_batch(outcome.batch_id).status == "undone"

    second = execute_plan(_plan(workspace), history=history)
    (documents / "a.pdf").write_bytes(b"edited afterwards")
    before = _every_file(workspace)
    with pytest.raises(UndoError, match="No files were changed"):
        undo_batch(second.batch_id, history)
    assert _every_file(workspace) == before


@pytest.mark.checklist("7", "Reasons are plain language, and CSV and JSON exports agree, including non-ASCII paths")
def test_reasons_and_exports(tmp_path: Path, workspace: Path, history: HistoryRepository) -> None:
    make_file(workspace / "Résumé 报告 🗂️.pdf", b"content")
    locked = make_file(workspace / "locked.pdf", b"content")
    plan = _plan(workspace)
    with _locked(locked):
        outcome = execute_plan(plan, history=history)
    assert (outcome.success_count, outcome.failed_count) == (1, 1)
    errors = [
        op.error for op in history.list_operations(outcome.batch_id) if op.status in (STATUS_FAILED, STATUS_SKIPPED)
    ]
    assert errors and all(error and "Traceback" not in error and "WinError" not in error for error in errors), errors

    write_export(history_export(history), tmp_path / "history.csv")
    write_export(history_export(history), tmp_path / "history.json")
    with open(tmp_path / "history.csv", encoding="utf-8-sig", newline="") as handle:
        from_csv = [(row["operation"], row["source"], row["status"]) for row in csv.DictReader(handle)]
    document = json.loads((tmp_path / "history.json").read_text(encoding="utf-8"))
    from_json = [(row["operation"], row["source"], row["status"]) for row in document["rows"]]
    assert from_csv == from_json
    assert (OP_MOVE, str(workspace / "Résumé 报告 🗂️.pdf"), STATUS_SUCCESS) in from_csv


# ----- 8. Interface and lifecycle -------------------------------------------


@pytest.mark.checklist("8", "Every page, scan, cancel, monitoring, both themes and closing work without a traceback")
def test_interface_walk(app, workspace: Path, caplog: pytest.LogCaptureFixture) -> None:
    from smart_file_organizer.ui import theme
    from smart_file_organizer.ui.app_window import NAV_ITEMS

    errors: list[str] = []
    app.report_callback_exception = lambda _type, value, _trace: errors.append(repr(value))
    for index in range(5_000):
        (workspace / f"file{index}.txt").touch()
    for appearance in ("light", "dark"):
        theme.configure_appearance(appearance)
        for key, _label in NAV_ITEMS:
            app.show_page(key)
            app.update()
    app.start_scan(str(workspace), False)
    app.cancel_scan()
    wait_until_idle(app)
    assert app.ctx.last_scan.cancelled
    app.start_scan(str(workspace), False)
    wait_until_idle(app)
    assert app.ctx.last_scan.file_count == 5_000
    app.ctx.settings.watch_folders = [str(workspace)]
    app.show_page("automation")
    page = app.page("automation")
    page._start()
    app.update()
    page._pause()
    page._resume()
    page._stop()
    deadline = time.monotonic() + 60
    while not app.ctx.watches.all_stopped():
        assert time.monotonic() < deadline
        app.update()
    app.on_close()
    assert not errors
    assert not [record for record in caplog.records if record.exc_info]
