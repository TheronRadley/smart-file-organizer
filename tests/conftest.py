"""Shared fixtures. Every test works in its own temporary directory.

The application data directory is redirected for each test, so the suite never
reads or writes a real user profile or a real user folder.
"""

from __future__ import annotations

import gc
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from smart_file_organizer.config import (
    DATABASE_FILE_NAME,
    DEFAULT_EXCLUDED_FOLDERS,
    DEFAULT_EXCLUDED_PATTERNS,
    SETTINGS_FILE_NAME,
    load_settings,
)
from smart_file_organizer.core.classifier import Classifier
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import ScanOptions
from smart_file_organizer.database.db import Database, open_database
from smart_file_organizer.ui.context import AppContext
from smart_file_organizer.utils.paths import DATA_DIR_ENV_VAR

_closed_windows: list[bool] = []
FIXED_MTIME = 1_700_000_000  # deterministic timestamps for synthetic files


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "appdata"
    monkeypatch.setenv(DATA_DIR_ENV_VAR, str(data_dir))
    return data_dir


@pytest.fixture(autouse=True)
def record_checklist_item(request: pytest.FixtureRequest, record_property) -> None:
    """Carry the checklist section and wording into the report that a recorded run is built from."""
    if marker := request.node.get_closest_marker("checklist"):
        section, check = marker.args
        record_property("checklist_section", section)
        record_property("checklist_check", check)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "history-test.sqlite3")
    yield db
    db.close()


@pytest.fixture
def history(database: Database) -> HistoryRepository:
    return HistoryRepository(database)


@pytest.fixture
def classifier() -> Classifier:
    return Classifier()


@pytest.fixture
def options() -> ScanOptions:
    return ScanOptions(
        recursive=False,
        excluded_folders=DEFAULT_EXCLUDED_FOLDERS,
        excluded_patterns=DEFAULT_EXCLUDED_PATTERNS,
    )


@pytest.fixture
def recursive_options(options: ScanOptions) -> ScanOptions:
    return ScanOptions(
        recursive=True,
        excluded_folders=options.excluded_folders,
        excluded_patterns=options.excluded_patterns,
    )


def make_file(path: Path, content: bytes = b"data", mtime: int | None = FIXED_MTIME) -> Path:
    """Create a synthetic file (and parent folders) with deterministic content and timestamp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def symlinks_supported(directory: Path) -> bool:
    """Probe whether this environment allows creating symbolic links."""
    probe_target = directory / "_probe_target"
    probe_link = directory / "_probe_link"
    probe_target.write_text("x")
    try:
        os.symlink(probe_target, probe_link)
    except (OSError, NotImplementedError):
        return False
    finally:
        for candidate in (probe_link, probe_target):
            if candidate.is_symlink() or candidate.exists():
                candidate.unlink()
    return True


def is_root_user() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.fixture(autouse=True)
def discard_closed_windows() -> None:
    """A closed window's leftovers must be finalized here, not by a worker thread of the next test."""
    if _closed_windows:
        _closed_windows.clear()
        gc.collect()


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The real window with a scratch profile. Confirmations are accepted and kept in ``app.questions``."""
    from .test_startup_smoke import REQUIRE_GUI, require_desktop

    require_desktop()
    if not REQUIRE_GUI:
        pytest.importorskip("customtkinter")
    from smart_file_organizer.ui.app_window import App
    from smart_file_organizer.ui.components import dialogs

    questions: list[str] = []

    def confirm(_parent, _title, message: str) -> bool:
        questions.append(message)
        return True

    def unexpected(_parent, title: str, message: str) -> None:
        raise AssertionError(f"Unexpected dialog: {title}: {message}")

    monkeypatch.setattr(dialogs, "confirm", confirm)
    monkeypatch.setattr(dialogs, "error", unexpected)
    monkeypatch.setattr(dialogs, "info", unexpected)
    data_dir = tmp_path / "appdata"
    data_dir.mkdir()
    settings_path = data_dir / SETTINGS_FILE_NAME
    database, _ = open_database(data_dir / DATABASE_FILE_NAME)
    window = None
    try:
        window = App(
            AppContext(
                settings=load_settings(settings_path),
                settings_path=settings_path,
                data_dir=data_dir,
                database=database,
                history=HistoryRepository(database),
                log_path=data_dir / "app.log",
            )
        )
        window.questions = questions
        window.update()
        yield window
    finally:
        if window is not None:
            window.on_close()
            _closed_windows.append(True)
        database.close()


def describe_threads(folder: Path) -> str:
    """Where every other thread is, sampled over 5 seconds, and how the disk responds meanwhile.

    Tells code that ignores a stop request from one system call that the disk is holding up.
    """
    seen: dict[str, dict[str, int]] = {}
    latency = 0.0
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    for _sample in range(50):
        for ident, frame in sys._current_frames().items():
            if ident != threading.get_ident():
                where = f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno} {frame.f_locals.get('path', '')}"
                counts = seen.setdefault(str(names.get(ident)), {})
                counts[where] = counts.get(where, 0) + 1
        before = time.monotonic()
        with open(folder.parent / "probe.bin", "wb") as handle:
            handle.write(b"x")
            os.fsync(handle.fileno())
        latency = max(latency, time.monotonic() - before)
        time.sleep(0.1)
    top = {name: sorted(counts.items(), key=lambda item: -item[1])[:4] for name, counts in seen.items()}
    return f"slowest synced write {latency:.2f} s; samples {top}"


def wait_until_idle(app) -> None:
    deadline = time.monotonic() + 30
    while app.runner.any_busy():
        assert time.monotonic() < deadline, describe_threads(app.ctx.data_dir)
        app.update()
        time.sleep(0.01)
    app.update()
