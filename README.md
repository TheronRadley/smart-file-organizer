<div align="center">

<img src="assets/logo.png" alt="Smart File Organizer" width="640">

<br>

**Sort your files - with a preview, a safety net, and an undo button.**

Smart File Organizer is a Windows desktop app that organizes messy folders
with a preview, guarded moves, and a local history. Automation without preview is opt-in.
Undo is available for recorded moves when the files and their original locations still pass safety checks.

<br>

[![Tests](https://github.com/TheronRadley/smart-file-organizer/actions/workflows/tests.yml/badge.svg)](https://github.com/TheronRadley/smart-file-organizer/actions/workflows/tests.yml)
[![Windows build](https://github.com/TheronRadley/smart-file-organizer/actions/workflows/build-windows.yml/badge.svg)](https://github.com/TheronRadley/smart-file-organizer/actions/workflows/build-windows.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6?logo=windows&logoColor=white)](#requirements)
[![Version](https://img.shields.io/badge/Version-0.1.0.dev0-6366F1)](CHANGELOG.md)
[![License: Source-Available](https://img.shields.io/badge/License-Source--Available%20%C2%B7%20Free%2C%20No%20Sale-A855F7)](LICENSE)

<br>

[User Guide](docs/USER_GUIDE.md) · [Safety Guarantees](docs/SAFETY.md) · [Architecture](docs/ARCHITECTURE.md) · [Changelog](CHANGELOG.md) · [Releasing](docs/RELEASING.md) · [Contributing](CONTRIBUTING.md)

</div>

---

## Why Smart File Organizer?

Most organizers move first and explain later. This one is built the other way around:

- **Preview before manual moves.** Scan a folder, inspect the exact plan, run a dry run, then apply only the moves you selected.
- **No-clobber moves.** Previews show how collisions will be handled. Approved moves use the platform’s non-replacing rename and are refused if the destination is no longer free - see [Safety](docs/SAFETY.md) for the exact guarantees and their limits.
- **Guarded undo and recovery.** History can reverse recorded moves whose files and original locations still pass validation. A batch cut short by a crash or a cancellation can be resumed or undone; see [Safety](docs/SAFETY.md) for when Undo is unavailable.
- **Optional content checks.** Compare a SHA-256 of every file before and after its move, and again before Undo.
- **Private by design.** Everything runs on your machine. No accounts, no network requests, no telemetry.

## Features

| | |
|---|---|
| **Organize** | Sort by type (10 categories + Other), extension, or modified month - with per-file selection and collision handling |
| **Duplicate Finder** | Groups identical files by size and SHA-256, reports recoverable space, and never deletes anything |
| **Large Files** | Surfaces the biggest files above a threshold, with honest incomplete-result warnings |
| **Automation** | Optional folder monitoring - preview-first by default, waits for files to appear stable, supports cooperative stop |
| **History & Recovery** | Local move journal, guarded undo, resumable batches, and guidance for uncertain files |
| **Reports** | Export history, scans, and duplicate reports to spreadsheet-safe CSV or JSON |

## Safety at a glance

- Detected symbolic links and Windows junctions are skipped; the app’s own data folder is excluded
- Source type, identity (when available), size and modification time are rechecked before each move
- Exports refuse to silently overwrite an existing report
- Stop cancels watcher work without waiting on the window thread; a file operation already in progress may finish

The full guarantees, limits, and threat model live in **[docs/SAFETY.md](docs/SAFETY.md)**.

## Quick start

There is no published release yet, so run the app from source or [build the installer](#building-the-windows-executable-and-installer).

**Requirements:** Windows 10 or 11 · Python 3.12+ (from source) · no administrator rights

```powershell
git clone https://github.com/TheronRadley/smart-file-organizer.git
cd smart-file-organizer
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

On macOS and Linux, use `python3.12 -m venv .venv && source .venv/bin/activate`, then install and
run the same way. A desktop session and Tcl/Tk for your Python are required: run `python -m tkinter`
in the environment and check that a small window opens. If Tk is missing, install the Tk package
for your Python (for example `python3-tk` on Debian/Ubuntu for the distro Python, or
`brew install python-tk@3.12` for Homebrew Python 3.12). `pip install .` also provides the
`smart-file-organizer` command; use the pinned requirements when reproducing CI.

## Building the Windows executable and installer

```powershell
python -m pip install -r requirements-dev.txt
python scripts/build_windows.py             # dist\SmartFileOrganizer\SmartFileOrganizer.exe
python scripts/smoke_windows.py             # tests it in a temporary profile
python scripts/build_installer.py           # dist\installer\SmartFileOrganizer-<version>-setup.exe
python scripts/smoke_installer_windows.py   # installs, updates and uninstalls it
```

The installer needs [Inno Setup 6](https://jrsoftware.org/isinfo.php). The **Windows build** workflow
runs these same scripts and uploads both results. Versions, tags and signing are covered in
[docs/RELEASING.md](docs/RELEASING.md).

## Development

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest            # tests use temporary folders only - never your real files
ruff check .
ruff format --check .
```

CI also runs the interface tests on Windows, tests of the packaged app and the installer, a `pip-audit` dependency audit, and the [Windows safety checklist](docs/WINDOWS_SAFETY_CHECKLIST.md). That document also lists the checks that still need a person.

## Where your data lives

| Item | Location |
|---|---|
| Settings | `%APPDATA%\SmartFileOrganizer\settings.json` |
| History | `%APPDATA%\SmartFileOrganizer\history.sqlite3` |
| Log | `%APPDATA%\SmartFileOrganizer\app.log` |

Set `SFO_DATA_DIR` to use a different folder. The app excludes that folder from organization and allows only one running instance per data directory.

## Status

Early development (`0.1.0.dev0`). There is no published release yet, and code signing is prepared but not turned on: it needs a certificate issued to the author. The core logic is tested on Windows, Linux, and macOS runners, and the Windows safety checklist runs on Windows Server 2022, Windows Server 2025 and Windows 11. Still to be done by a person: a full visual review, Windows 10, and a physical USB stick and network share. Honest, specific status - no surprises, just like the app.

## License

**Free to use, study, modify, and fork - never to sell, and never to pass off as your own.**

Smart File Organizer is source-available under the [Smart File Organizer License](LICENSE). Anyone may use, copy, modify, and redistribute it free of charge with attribution. Selling it (or any fork of it), claiming authorship, impersonating the author, or using the name and logo to imply official status is prohibited.

---

<div align="center">
<sub>Built with Python & CustomTkinter · Runs 100% locally · Your files stay yours</sub>
</div>
