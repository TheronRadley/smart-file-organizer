"""Install, update and uninstall the built installer for the current user, checking each step.

Refuses to run where Smart File Organizer is already installed, so it can never
remove a copy someone uses.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from release import current_version
from smoke_windows import close_window, start_app, wait_for

ROOT = Path(__file__).resolve().parents[1]
ISS = ROOT / "packaging" / "windows" / "installer.iss"
QUIET = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]


def uninstall_entry() -> dict[str, str] | None:
    """What Windows shows for this app under Settings > Apps, or None when it is not installed."""
    import winreg

    app_id = re.search(r"^AppId=\{(\{[0-9A-F-]+\})", ISS.read_text(encoding="utf-8"), re.MULTILINE)
    assert app_id is not None
    path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{app_id[1]}_is1"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, path) as key:
                names = ("DisplayName", "DisplayVersion", "Publisher", "InstallLocation")
                return {name: str(winreg.QueryValueEx(key, name)[0]) for name in names}
        except OSError:
            continue
    return None


def install(setup: Path, target: Path, log: Path) -> int:
    command = [str(setup), *QUIET, "/CURRENTUSER", f"/DIR={target}", f"/LOG={log}"]
    return subprocess.run(command, check=False, timeout=300).returncode


def require(condition: object, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def user_data() -> dict[str, int]:
    folder = Path(os.environ["APPDATA"]) / "SmartFileOrganizer"
    return {str(path): path.stat().st_mtime_ns for path in folder.rglob("*")} if folder.is_dir() else {}


def check(setup: Path, scratch: Path) -> None:
    target, log = scratch / "Smart File Organizer", scratch / "setup.log"
    exe, data_before = target / "SmartFileOrganizer.exe", user_data()
    shortcut = Path(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs\Smart File Organizer.lnk")

    require(install(setup, target, log) == 0, "The installer reported an error")
    require(exe.is_file() and (target / "LICENSE.txt").is_file(), "Installed files are missing")
    require(shortcut.is_file(), "There is no Start menu shortcut")
    entry = uninstall_entry()
    require(entry and entry["DisplayVersion"] == current_version(), f"Wrong entry in Installed apps: {entry}")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "smoke_windows.py"), str(exe)], check=True)

    # Updating while the app is open must be refused, because it could be moving files.
    process, window = start_app(exe, scratch / "running")
    try:
        require(install(setup, target, log) != 0, "Setup replaced files while the app was running")
        require(process.poll() is None, "Setup closed the running app")
    finally:
        close_window(window)
        try:
            process.wait(30)
        finally:
            process.kill()

    stale = target / "_internal" / "from-previous-version.txt"
    stale.write_text("stale", encoding="utf-8")
    require(install(setup, target, log) == 0, "The update reported an error")
    require(exe.is_file() and not stale.exists(), "The update kept a library file of the previous version")

    subprocess.run([str(target / "unins000.exe"), *QUIET], check=True, timeout=300)
    wait_for("the uninstaller to finish", lambda: not target.exists())  # It continues from a temporary copy.
    require(uninstall_entry() is None and not shortcut.exists(), "Uninstalling left an entry or a shortcut")
    require(user_data() == data_before, "Installing or uninstalling touched the user's history or settings")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default = ROOT / "dist" / "installer" / f"SmartFileOrganizer-{current_version()}-setup.exe"
    parser.add_argument("setup", nargs="?", type=Path, default=default)
    setup = parser.parse_args().setup.resolve()
    if sys.platform != "win32":
        raise SystemExit("The installer only runs on Windows.")
    if not setup.is_file():
        parser.error(f"Installer not found: {setup}. Build it with scripts/build_installer.py first.")
    if uninstall_entry() is not None:
        raise SystemExit("Smart File Organizer is already installed here; this test would remove it.")
    with TemporaryDirectory(prefix="sfo-installer-") as scratch:
        try:
            check(setup, Path(scratch))
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            log = Path(scratch) / "setup.log"
            if log.is_file():
                print("\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]))
            raise SystemExit(f"Installer smoke test failed: {exc}") from exc
    print("Install, first run, refusal while running, update, and uninstall passed. User data was not touched.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
