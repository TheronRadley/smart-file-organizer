"""Launch the built executable and verify the packaged desktop workflow and its lifecycle."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

# Locate the project and the usual output of the Windows build.
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXE = ROOT / "dist" / "SmartFileOrganizer" / "SmartFileOrganizer.exe"
WINDOW_TITLE = "Smart File Organizer"
WM_CLOSE = 0x0010


def wait_for(what: str, ready: Callable[[], object], seconds: float = 60) -> object:
    deadline = time.monotonic() + seconds
    while not (result := ready()):
        if time.monotonic() > deadline:
            raise RuntimeError(f"Timed out waiting for {what}")
        time.sleep(0.1)
    return result


def app_window(pid: int) -> int | None:
    """The visible main window of this process, found the way another program would find it."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(window, _parameter):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(window, title, 256)
        if owner.value == pid and user32.IsWindowVisible(window) and title.value.startswith(WINDOW_TITLE):
            found.append(window)
        return True

    user32.EnumWindows(visit, 0)
    return found[0] if found else None


def close_window(window: int) -> None:
    """Ask the window to close, exactly as its close button does."""
    import ctypes

    ctypes.WinDLL("user32").PostMessageW(ctypes.c_void_p(window), WM_CLOSE, 0, 0)


def start_app(exe: Path, data_dir: Path) -> tuple[subprocess.Popen[bytes], int]:
    process = subprocess.Popen([str(exe)], cwd=data_dir.parent, env={**os.environ, "SFO_DATA_DIR": str(data_dir)})
    try:
        window = wait_for("the main window", lambda: process.poll() is not None or app_window(process.pid))
        if process.poll() is not None:
            raise RuntimeError(f"The app exited with code {process.returncode} instead of opening")
        return process, int(window)  # type: ignore[call-overload]
    except BaseException:
        process.kill()
        raise


def check_round_trip(exe: Path, data_dir: Path) -> None:
    # Run the app’s quick self-test with its data redirected to the temporary folder.
    subprocess.run(
        [str(exe), "--smoke-test"],
        cwd=data_dir.parent,
        env={**os.environ, "SFO_DATA_DIR": str(data_dir)},
        # Stop waiting after 90 seconds; report an error if the app fails.
        timeout=90,
        check=True,
    )
    # The app writes this note only after the test completes successfully.
    if (data_dir / "smoke-ok.txt").read_text(encoding="utf-8").strip() != "passed":
        raise RuntimeError("The executable did not report a successful round trip")


def check_lifecycle(exe: Path, data_dir: Path) -> None:
    """Kill the running app, start it again, then close it normally."""
    process, _window = start_app(exe, data_dir)
    process.kill()
    process.wait(30)
    process, window = start_app(exe, data_dir)
    try:
        close_window(window)
        code = process.wait(30)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("The process was still running 30 seconds after its window was closed") from exc
    finally:
        process.kill()
    if code != 0:
        raise RuntimeError(f"Closing the window ended the process with code {code}")
    log = (data_dir / "app.log").read_text(encoding="utf-8")
    if "Traceback" in log or "Application closing" not in log:
        raise RuntimeError("The log shows an error or no clean shutdown")


def main() -> int:
    # Allow a different built app file to be supplied on the command line.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", nargs="?", default=DEFAULT_EXE, type=Path)
    exe = parser.parse_args().executable.resolve()
    # Stop with a helpful message when there is no built app to test.
    if not exe.is_file():
        parser.error(f"Executable not found: {exe}. Build it with scripts/build_windows.py first.")
    # Use a temporary folder so the test never uses the person’s real app data.
    with TemporaryDirectory(prefix="sfo-packaged-smoke-") as scratch:
        for check in (check_round_trip, check_lifecycle):
            data_dir = Path(scratch) / check.__name__
            try:
                check(exe, data_dir)
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                # Show the saved log, if available, to help explain a failure.
                log = data_dir / "app.log"
                if log.is_file():
                    print(log.read_text(encoding="utf-8", errors="replace"))
                raise SystemExit(f"Packaged smoke test failed in {check.__name__}: {exc}") from exc
    # The temporary folder has now been removed.
    print(
        "Packaged startup, navigation, preview, cancel, resume, verify, undo, restart after a kill, and close passed."
    )
    return 0


# Run the test only when this script is launched directly.
if __name__ == "__main__":
    if sys.platform != "win32":
        raise SystemExit("The packaged app only runs on Windows.")
    raise SystemExit(main())
