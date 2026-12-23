"""Launch the built executable and verify the packaged desktop workflow."""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

# Locate the project and the usual output of the Windows build.
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXE = ROOT / "dist" / "SmartFileOrganizer" / "SmartFileOrganizer.exe"


def main() -> int:
    # Allow a different built app file to be supplied on the command line.
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", nargs="?", default=DEFAULT_EXE, type=Path)
    exe = parser.parse_args().executable.resolve()
    # Stop with a helpful message when there is no built app to test.
    if not exe.is_file():
        parser.error(f"Executable not found: {exe}. Build it with scripts/build_windows.py first.")
    # Use a temporary folder so the test never uses the person’s real app data.
    with TemporaryDirectory(prefix="sfo-packaged-smoke-") as scratch:
        data_dir = Path(scratch) / "profile"
        try:
            # Run the app’s quick self-test with its data redirected to the temporary folder.
            subprocess.run(
                [str(exe), "--smoke-test"],
                cwd=scratch,
                env={**os.environ, "SFO_DATA_DIR": str(data_dir)},
                # Stop waiting after 90 seconds; report an error if the app fails.
                timeout=90,
                check=True,
            )
            # The app writes this note only after the test completes successfully.
            if (data_dir / "smoke-ok.txt").read_text(encoding="utf-8").strip() != "passed":
                raise RuntimeError("The executable did not report a successful round trip")
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            # Show the saved log, if available, to help explain a failure.
            log = data_dir / "app.log"
            if log.is_file():
                print(log.read_text(encoding="utf-8", errors="replace"))
            raise SystemExit(f"Packaged smoke test failed: {exc}") from exc
    # The temporary folder has now been removed.
    print("Packaged startup, navigation, preview, cancel, resume, verify, and undo passed.")
    return 0


# Run the test only when this script is launched directly.
if __name__ == "__main__":
    raise SystemExit(main())
