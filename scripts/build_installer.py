"""Compile the Windows installer around an existing dist/SmartFileOrganizer build.

A signed release needs two passes, because the uninstaller is inside the installer:
``--prepare-uninstaller DIR`` writes it to DIR for signing, and
``--signed-uninstaller DIR`` then builds the installer with the signed copy.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from release import current_version, numeric_version

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "windows" / "installer.iss"
EXECUTABLE = ROOT / "dist" / "SmartFileOrganizer" / "SmartFileOrganizer.exe"


def find_compiler() -> str:
    if found := shutil.which("ISCC"):
        return found
    for base in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        for folder in ("Inno Setup 6", r"Programs\Inno Setup 6"):
            candidate = Path(os.environ.get(base, "")) / folder / "ISCC.exe"
            if candidate.is_file():
                return str(candidate)
    raise SystemExit("Inno Setup 6 was not found. Install it from https://jrsoftware.org/isdl.php")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    passes = parser.add_mutually_exclusive_group()
    passes.add_argument("--prepare-uninstaller", type=Path, metavar="DIR")
    passes.add_argument("--signed-uninstaller", type=Path, metavar="DIR")
    options = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("The installer must be built on Windows.")
    if not EXECUTABLE.is_file():
        raise SystemExit("Build the app first with scripts/build_windows.py.")
    version = current_version()
    command = [
        find_compiler(),
        "/Qp",
        f"/DAppVersion={version}",
        f"/DNumericVersion={'.'.join(map(str, numeric_version(version)))}",
    ]
    if folder := options.prepare_uninstaller or options.signed_uninstaller:
        folder = folder.resolve()
        folder.mkdir(parents=True, exist_ok=True)
        command.append(f"/DSignedUninstallerDir={folder}")
    code = subprocess.run([*command, str(SCRIPT)], check=False).returncode
    if options.prepare_uninstaller:
        # Inno Setup writes the unsigned uninstaller, then stops and asks for it to be signed.
        prepared = list(folder.glob("uninst*.e32"))
        if code == 0 or len(prepared) != 1:
            raise SystemExit(f"Expected one uninstaller waiting for a signature, found {len(prepared)} (exit {code}).")
        print(f"Sign this file, then run again with --signed-uninstaller: {prepared[0]}")
        return 0
    if code == 0:
        print(ROOT / "dist" / "installer" / f"SmartFileOrganizer-{version}-setup.exe")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
