"""Structured logging: a rotating file in the data folder plus warnings on the console."""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

# Include the time, importance, source, and message in each log entry.
LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
# Keep each log file near one million bytes and retain up to three older files.
MAX_BYTES = 1_000_000
BACKUP_COUNT = 3


def configure_logging(log_path: Path, *, level: int = logging.INFO) -> None:
    """Send INFO and above to ``log_path`` (rotated) and WARNING and above to stderr."""
    # Make the log folder if needed, including any missing parent folders.
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # Set up the shared log used by the app’s own files.
    root = logging.getLogger("smart_file_organizer")
    root.setLevel(level)
    # Avoid adding duplicate outputs if setup is called more than once.
    if getattr(root, "_sfo_configured", False):
        return
    # Save messages to a file, replacing old log files as they fill up.
    file_handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root.addHandler(file_handler)
    # Also show warnings in the console when the app has one.
    if sys.stderr is not None:  # The windowed Windows executable has no console.
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(logging.WARNING)
        console.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(console)
    # Remember that outputs were installed so a second call will not duplicate them.
    root._sfo_configured = True  # type: ignore[attr-defined]  # guards against duplicate handlers
