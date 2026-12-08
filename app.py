"""Convenience launcher: ``python app.py`` runs the desktop application from a source checkout."""

from __future__ import annotations

import sys
from pathlib import Path

# Find the source folder next to this launcher.
SOURCE_DIR = Path(__file__).resolve().parent / "src"
# Let Python find the app there when running from a downloaded copy of the project.
if SOURCE_DIR.is_dir() and str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

# Load the app only after adding its source folder to the search list.
from smart_file_organizer.main import main  # noqa: E402

# Start the app when this file is run directly, and pass its result to the system.
if __name__ == "__main__":
    raise SystemExit(main())
