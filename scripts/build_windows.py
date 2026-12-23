"""Build the Windows executable and (by default) the Inno Setup installer.

Used identically by developers, the Windows build workflow, and the release
workflow, so the artifact that is tested is the artifact that ships:

    python scripts/build_windows.py                  # exe + installer
    python scripts/build_windows.py --exe-only       # exe only (sign it next)
    python scripts/build_windows.py --installer-only # installer around an existing exe
    python scripts/build_windows.py --dry-run        # print commands, build nothing

Signing is a separate step (scripts/sign_windows.py) so the executable can be
signed before the installer embeds it, and the installer signed afterwards.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR_NAME = "SmartFileOrganizer"
INSTALLER_SCRIPT = ROOT / "packaging" / "SmartFileOrganizer.iss"
ICON_PATH = ROOT / "assets" / "app.ico"
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z][0-9A-Za-z.-]*)?$")


def get_version(root: Path = ROOT) -> str:
    """Project version from pyproject.toml (the single source of truth)."""
    with open(root / "pyproject.toml", "rb") as handle:
        data = tomllib.load(handle)
    version = str(data["project"]["version"])
    return version


def validate_version(version: str) -> str:
    if not _VERSION_RE.match(version):
        raise ValueError(f"Version {version!r} is not a release version like 0.1.0 or 0.1.0-beta.1")
    return version


def version_tuple(version: str) -> tuple[int, int, int, int]:
    """Four numeric components for the Windows version resource."""
    core = version.split("-", 1)[0].split("+", 1)[0]
    parts = [int(part) for part in core.split(".")]
    parts = (parts + [0, 0, 0, 0])[:4]
    return tuple(max(0, min(65535, part)) for part in parts)  # type: ignore[return-value]


def version_info_text(version: str) -> str:
    """PyInstaller --version-file content carrying the release version."""
    numbers = version_tuple(version)
    joined = ", ".join(str(number) for number in numbers)
    return f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({joined}),
    prodvers=({joined}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
      StringTable(
        '040904B0',
        [StringStruct('CompanyName', 'Smart File Organizer contributors'),
        StringStruct('FileDescription', 'Smart File Organizer'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', 'SmartFileOrganizer'),
        StringStruct('LegalCopyright', 'Source-available; see LICENSE'),
        StringStruct('OriginalFilename', 'SmartFileOrganizer.exe'),
        StringStruct('ProductName', 'Smart File Organizer'),
        StringStruct('ProductVersion', '{version}')])
      ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def pyinstaller_command(root: Path, version_info: Path, dist_dir: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        APP_DIR_NAME,
        "--icon",
        str(root / "assets" / "app.ico"),
        "--version-file",
        str(version_info),
        "--paths",
        str(root / "src"),
        "--collect-all",
        "customtkinter",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(root / "build" / "pyinstaller"),
        str(root / "app.py"),
    ]


def find_iscc() -> Path | None:
    """Locate the Inno Setup compiler, on PATH or in its usual install spots."""
    override = os.environ.get("SFO_ISCC")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    for name in ("iscc", "ISCC.exe", "inno setup compiler"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    program_files = [
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
    ]
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    for base in program_files:
        candidates.append(Path(base) / "Inno Setup 6" / "ISCC.exe")
        candidates.append(Path(base) / "Inno Setup 5" / "ISCC.exe")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Inno Setup 6" / "ISCC.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def installer_command(iscc: Path, root: Path, version: str, dist_dir: Path) -> list[str]:
    return [
        str(iscc),
        f"/DAppVersion={version}",
        f"/DSourceDir={dist_dir / APP_DIR_NAME}",
        f"/DOutputDir={dist_dir}",
        str(root / "packaging" / "SmartFileOrganizer.iss"),
    ]


def _run(command: list[str], *, dry_run: bool, root: Path) -> None:
    print(" ".join(f'"{part}"' if " " in part else part for part in command), flush=True)
    if dry_run:
        return
    completed = subprocess.run(command, cwd=root, check=False)
    if completed.returncode != 0:
        raise SystemExit(f"Command failed with exit code {completed.returncode}: {command[0]}")


def build_exe(root: Path, version: str, dist_dir: Path, *, dry_run: bool) -> Path:
    build_dir = root / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    version_info = build_dir / "version_info.txt"
    version_info.write_text(version_info_text(version), encoding="utf-8")
    _run(pyinstaller_command(root, version_info, dist_dir), dry_run=dry_run, root=root)
    exe = dist_dir / APP_DIR_NAME / f"{APP_DIR_NAME}.exe"
    if not dry_run and not exe.is_file():
        raise SystemExit(f"PyInstaller finished but {exe} does not exist")
    return exe


def build_installer(root: Path, version: str, dist_dir: Path, *, dry_run: bool, iscc: Path | None) -> Path | None:
    exe_dir = dist_dir / APP_DIR_NAME
    if not dry_run and not (exe_dir / f"{APP_DIR_NAME}.exe").is_file():
        raise SystemExit(f"Installer requested but {exe_dir} has no executable; build the exe first")
    compiler = iscc or find_iscc()
    if compiler is None:
        if dry_run:
            print("ISCC not found (dry run): would use Inno Setup compiler from PATH/install folder")
            return None
        raise SystemExit(
            "Inno Setup compiler (ISCC.exe) not found. Install Inno Setup 6 from "
            "https://jrsoftware.org/isinfo.php or set SFO_ISCC to its path."
        )
    _run(installer_command(compiler, root, version, dist_dir), dry_run=dry_run, root=root)
    installer = dist_dir / f"{APP_DIR_NAME}-Setup-{version}.exe"
    if not dry_run and not installer.is_file():
        raise SystemExit(f"Inno Setup finished but {installer} does not exist")
    return installer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--exe-only", action="store_true", help="build only the executable")
    group.add_argument("--installer-only", action="store_true", help="wrap an existing executable in the installer")
    parser.add_argument("--skip-installer", action="store_true", help="alias for --exe-only")
    parser.add_argument("--dry-run", action="store_true", help="print the commands, build nothing")
    parser.add_argument("--iscc", type=Path, default=None, help="path to ISCC.exe")
    parser.add_argument("--dist-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args(argv)

    version = validate_version(get_version(ROOT))
    print(f"Smart File Organizer {version}")
    if args.installer_only:
        build_installer(ROOT, version, args.dist_dir, dry_run=args.dry_run, iscc=args.iscc)
    else:
        exe = build_exe(ROOT, version, args.dist_dir, dry_run=args.dry_run)
        print(f"Executable: {exe}")
        if not args.exe_only and not args.skip_installer:
            installer = build_installer(ROOT, version, args.dist_dir, dry_run=args.dry_run, iscc=args.iscc)
            if installer is not None:
                print(f"Installer: {installer}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
