"""Application entry point: acquire the data-folder lock, recover history, then show the window."""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from smart_file_organizer import __version__
from smart_file_organizer.config import DATABASE_FILE_NAME, LOG_FILE_NAME, SETTINGS_FILE_NAME, load_settings
from smart_file_organizer.core.history import HistoryRepository
from smart_file_organizer.core.instance import announce_running, try_acquire_instance_lock
from smart_file_organizer.core.recovery import unfinished_batches
from smart_file_organizer.database.db import open_database
from smart_file_organizer.logging_setup import configure_logging
from smart_file_organizer.utils.paths import DATA_DIR_ENV_VAR, app_data_dir

# Record startup messages and errors in the app log.
logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    # Read the optional quick-test setting from the command used to start the app.
    parser = argparse.ArgumentParser(prog="smart-file-organizer")
    parser.add_argument("--smoke-test", action="store_true", help="Run a desktop smoke test in an empty SFO_DATA_DIR")
    smoke = parser.parse_args(argv).smoke_test
    # Find the folder for settings, history, and logs.
    data_dir = app_data_dir().absolute()
    try:
        # The quick test must use an explicitly chosen empty folder, never real user data.
        if smoke and (not os.environ.get(DATA_DIR_ENV_VAR) or (data_dir.exists() and any(data_dir.iterdir()))):
            message = f"--smoke-test requires an empty directory set via {DATA_DIR_ENV_VAR}."
            return _startup_error(message, smoke=smoke)
        # Create the data folder if it does not already exist.
        data_dir.mkdir(parents=True, exist_ok=True)
        # Only one running app may write to this data folder at a time.
        lock = try_acquire_instance_lock(data_dir)
        if lock is None:
            return _startup_error(
                f"Smart File Organizer could not lock its data folder:\n{data_dir}\n\n"
                "Close the other instance or check your permissions, then try again.",
                smoke=smoke,
            )
        announce_running()
        # Keep the lock through startup recovery, every write, and database close.
        with lock:
            return _run(data_dir, smoke=smoke)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        # Record startup failures and show a message instead of silently closing.
        logger.exception("Smart File Organizer could not start")
        return _startup_error(f"Smart File Organizer could not start: {exc}", smoke=smoke)


def _run(data_dir: Path, *, smoke: bool) -> int:
    # Set up logging before loading saved data so startup problems can be recorded.
    log_path = data_dir / LOG_FILE_NAME
    configure_logging(log_path)
    logger.info("Starting Smart File Organizer %s (data folder %s)", __version__, data_dir)
    # Load saved choices and open the file that holds the operation history.
    settings_path = data_dir / SETTINGS_FILE_NAME
    settings = load_settings(settings_path)
    database, recovered = open_database(data_dir / DATABASE_FILE_NAME)
    try:
        # Mark unfinished earlier operations so the user can receive recovery guidance.
        history = HistoryRepository(database)
        interrupted = history.recover_interrupted()
        if interrupted:
            logger.warning("%d operation(s) were left unfinished and need recovery guidance", interrupted)
        unfinished = sum(batch.status in ("interrupted", "undo_partial") for batch in unfinished_batches(history))

        # Keep tkinter out of headless logic and failure paths before startup.
        try:
            from tkinter import TclError

            from smart_file_organizer.ui.app_window import App
            from smart_file_organizer.ui.context import AppContext
        except ImportError as exc:
            raise RuntimeError("The desktop requires Tcl/Tk and CustomTkinter. See the setup guide.") from exc

        # Give the window access to shared settings, history, and file locations.
        context = AppContext(
            settings=settings,
            settings_path=settings_path,
            data_dir=data_dir,
            database=database,
            history=history,
            log_path=log_path,
            recovered_database=recovered,
        )
        # Turn window-opening problems into a clear startup error.
        try:
            app = App(context)
        except TclError as exc:
            raise RuntimeError(f"Could not open the desktop window: {exc}") from exc
        # In test mode, run the short desktop check instead of normal use.
        if smoke:
            from smart_file_organizer.ui.startup_smoke import schedule_smoke

            return schedule_smoke(app)
        # If damaged history was saved aside, notify the user after the window appears.
        if recovered is not None:
            app.after(
                300,
                lambda: app.notify(
                    f"The history database was damaged and has been preserved as {recovered.name}. "
                    "A new history was started."
                ),
            )
        elif unfinished:
            app.after(
                300,
                lambda: app.notify(f"{unfinished} batch(es) did not finish. Open History to resume or review them."),
            )
        # Keep the window open and respond to user actions until it closes.
        app.mainloop()
        return 0
    finally:
        # Close the history file even if startup or the window fails.
        database.close()


def _startup_error(message: str, *, smoke: bool) -> int:
    # Print errors when there is a console; otherwise show a Windows message box.
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    elif sys.platform == "win32" and not smoke:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "Smart File Organizer", 0x10)
    # A nonzero result tells the system that startup failed.
    return 1


# Start the app when this file is run directly.
if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
