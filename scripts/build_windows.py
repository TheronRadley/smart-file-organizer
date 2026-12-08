"""Build the Windows distribution using the same entry point as CI."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

# Find the project folder regardless of where this script was started.
ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    # This packaged Windows app must be built on a Windows machine.
    if sys.platform != "win32":
        raise SystemExit("The Windows executable must be built on Windows.")
    # Build the command as separate pieces so paths are passed safely.
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        # Replace previous build output without asking, and clear old build files.
        "--noconfirm",
        "--clean",
        # Create a desktop app without opening a console window.
        "--windowed",
        # Name the packaged app and let the builder find our source files.
        "--name",
        "SmartFileOrganizer",
        "--paths",
        "src",
        # Include the desktop interface library and its needed files.
        "--collect-all",
        "customtkinter",
        # Start the packaged app through the same launcher used from source.
        "app.py",
    ]
    # Run from the project folder and return the builder’s success or failure code.
    return subprocess.run(command, cwd=ROOT, check=False).returncode


# Run these instructions only when this script is launched directly.
if __name__ == "__main__":
    raise SystemExit(main())
