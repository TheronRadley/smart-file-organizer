"""Build the Windows distribution using the same entry point as CI."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from release import current_version, numeric_version

# Find the project folder regardless of where this script was started.
ROOT = Path(__file__).resolve().parents[1]

# What Windows shows under Properties > Details for the executable.
VERSION_RESOURCE = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}),
  kids=[
    StringFileInfo([StringTable("040904B0", [
      StringStruct("CompanyName", "TheronRadley"),
      StringStruct("FileDescription", "Smart File Organizer"),
      StringStruct("FileVersion", "{version}"),
      StringStruct("InternalName", "SmartFileOrganizer"),
      StringStruct("LegalCopyright", "Copyright (c) 2026 TheronRadley"),
      StringStruct("OriginalFilename", "SmartFileOrganizer.exe"),
      StringStruct("ProductName", "Smart File Organizer"),
      StringStruct("ProductVersion", "{version}"),
    ])]),
    VarFileInfo([VarStruct("Translation", [1033, 1200])]),
  ],
)
"""


def main() -> int:
    # This packaged Windows app must be built on a Windows machine.
    if sys.platform != "win32":
        raise SystemExit("The Windows executable must be built on Windows.")
    # Record the version in the executable itself, from the one place that defines it.
    version = current_version()
    resource = ROOT / "build" / "version_info.txt"
    resource.parent.mkdir(exist_ok=True)
    resource.write_text(VERSION_RESOURCE.format(numbers=numeric_version(version), version=version), encoding="utf-8")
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
        "--icon",
        str(ROOT / "assets" / "app.ico"),
        # The same icon again, as a file the running app can load for its window.
        "--add-data",
        f"{ROOT / 'assets' / 'app.ico'}:assets",
        "--version-file",
        str(resource),
        "--paths",
        "src",
        # Include the desktop interface library and its needed files.
        "--collect-all",
        "customtkinter",
        # Start the packaged app through the same launcher used from source.
        "app.py",
    ]
    # Run from the project folder and return the builder’s success or failure code.
    code = subprocess.run(command, cwd=ROOT, check=False).returncode
    if code == 0:
        # The license requires every copy to include it.
        shutil.copyfile(ROOT / "LICENSE", ROOT / "dist" / "SmartFileOrganizer" / "LICENSE.txt")
    return code


# Run these instructions only when this script is launched directly.
if __name__ == "__main__":
    raise SystemExit(main())
