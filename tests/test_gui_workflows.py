"""Drive the real pages: verification setting, cancelled batch, Resume and Undo.

The core tests prove what these actions do. This proves the buttons reach them,
with the dialogs answered by the test. It needs a desktop; see test_startup_smoke.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from smart_file_organizer.config import DATABASE_FILE_NAME, SETTINGS_FILE_NAME, load_settings
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.models import STATUS_SUCCESS, ScanOptions
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.scanner import scan_folder
from smart_file_organizer.database.db import open_database
from smart_file_organizer.ui.context import AppContext

from .conftest import make_file
from .test_startup_smoke import REQUIRE_GUI, require_desktop


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
        database.close()


def _wait_until_idle(app) -> None:
    deadline = time.monotonic() + 30
    while app.runner.any_busy():
        assert time.monotonic() < deadline, "the background task did not finish"
        app.update()
        time.sleep(0.01)
    app.update()


def _rows(table) -> list[tuple[str, ...]]:
    return [table.tree.item(iid, "values") for iid in table.tree.get_children("")]


def test_settings_resume_and_undo_through_the_real_pages(app, workspace: Path) -> None:
    app.show_page("settings")
    settings_page = app.page("settings")
    assert not settings_page._verify.get()
    settings_page._verify.select()
    settings_page._save()
    assert app.ctx.settings.verify_content is True
    assert json.loads(app.ctx.settings_path.read_text(encoding="utf-8"))["verify_content"] is True

    names = [f"file{index}.pdf" for index in range(3)]
    for name in names:
        make_file(workspace / name, name.encode())
    stop = threading.Event()
    history = app.ctx.history
    outcome = execute_plan(
        build_plan(scan_folder(workspace, ScanOptions()), app.ctx.classifier),
        history=history,
        cancel_event=stop,
        progress=lambda *_: stop.set(),
    )
    assert outcome.cancelled and outcome.success_count == 1

    # Every action must be reachable at the smallest supported window size.
    app.geometry("1040x700")
    app.show_page("history")
    app.update()
    page = app.page("history")
    page.refresh()
    toolbar = page._note.master
    buttons = [child for child in toolbar.winfo_children() if child is not page._note]
    assert len(buttons) == 6
    for child in buttons:
        assert child.winfo_x() + child.winfo_width() <= toolbar.winfo_width(), "a toolbar button is cut off"

    (batch_row,) = page._batches.tree.get_children("")
    page._batches.select_rows([batch_row])
    app.update()
    assert sum("Not started" in row for row in _rows(page._operations)) == 2
    assert "never started" in page._banner._label.cget("text")

    page._resume()
    _wait_until_idle(app)
    assert "2 file(s) will be moved" in app.questions[-1]
    assert sorted(path.name for path in (workspace / "Documents").iterdir()) == names
    assert history.get_batch(outcome.batch_id).status == "completed"
    verified = [op.content_verified for op in history.list_operations(outcome.batch_id) if op.status == STATUS_SUCCESS]
    assert verified.count(True) == 2, "Resume must follow the verification setting"

    (batch_row,) = page._batches.tree.get_children("")
    page._batches.select_rows([batch_row])
    app.update()
    assert any("Verified" in row for row in _rows(page._operations))
    page._undo()
    _wait_until_idle(app)
    assert sorted(path.name for path in workspace.iterdir()) == names
    assert history.get_batch(outcome.batch_id).status == "undone"
