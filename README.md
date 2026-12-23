<div align="center">

<img src="assets/logo.png" alt="Smart File Organizer" width="640">

<br>

**Sort your files - with a preview, a safety net, and an undo button.**

Smart File Organizer is a Windows desktop app that organizes messy folders
without ever overwriting, deleting, or surprising you. Every move is previewed
first, recorded in history, and reversible.

<br>

[![Tests](https://github.com/TheronRadley/smart-file-organizer/actions/workflows/tests.yml/badge.svg)](https://github.com/TheronRadley/smart-file-organizer/actions/workflows/tests.yml)
[![Windows build](https://github.com/TheronRadley/smart-file-organizer/actions/workflows/build-windows.yml/badge.svg)](https://github.com/TheronRadley/smart-file-organizer/actions/workflows/build-windows.yml)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6?logo=windows&logoColor=white)](#requirements)
[![Version](https://img.shields.io/badge/Version-0.1.0-6366F1)](CHANGELOG.md)
[![License: Source-Available](https://img.shields.io/badge/License-Source--Available%20%C2%B7%20Free%2C%20No%20Sale-A855F7)](LICENSE)

<br>

[User Guide](docs/USER_GUIDE.md) · [Safety Guarantees](docs/SAFETY.md) · [Architecture](docs/ARCHITECTURE.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

</div>

---

## Why Smart File Organizer?

Most organizers move first and explain later. This one is built the other way around:

- **Preview before anything moves.** Scan a folder, inspect the exact plan, run a dry run, then apply only the moves you selected.
- **Built to never overwrite or delete.** Collisions are renamed (`name (2).ext`) or skipped, moves are identity-checked at the moment they run, and anything that cannot be verified fails closed - see [Safety](docs/SAFETY.md) for the exact guarantees and their limits.
- **Every move can be undone - and unfinished batches can be resumed.** Batches are recorded
  in a local history, reversed only when every file is exactly where it was left, and resumed
  after an interruption only for files that still match their history record. Optional SHA-256
  content verification (Settings) records a hash per move so undo and resume can prove a file
  was not replaced by a lookalike.
- **Private by design.** Everything runs on your machine. No accounts, no network requests, no telemetry.

## Features

| | |
|---|---|
| **Organize** | Sort by type (10 categories + Other), extension, or modified month - with per-file selection and collision handling |
| **Duplicate Finder** | Groups identical files by size and SHA-256, reports recoverable space, and never deletes anything |
| **Large Files** | Surfaces the biggest files above a threshold, with honest incomplete-result warnings |
| **Automation** | Optional folder monitoring - preview-first by default, waits for files to finish copying, stop means stop |
| **History & Recovery** | Full audit trail, guarded undo, resumable recovery for interrupted batches, and optional SHA-256 content verification |
| **Reports** | Export history, scans, and duplicate reports to spreadsheet-safe CSV or JSON |

## Safety at a glance

- Symbolic links and Windows junctions are never followed
- Source files are re-validated by identity immediately before each move
- Exports refuse to silently overwrite an existing report
- A stopped watcher starts no new moves and never runs two workers (a single file operation already in progress may finish)

The full guarantees, limits, and threat model live in **[docs/SAFETY.md](docs/SAFETY.md)**.

## Quick start

**Requirements:** Windows 10 or 11 · Python 3.12+ (from source) · no administrator rights

```powershell
git clone https://github.com/TheronRadley/smart-file-organizer.git
cd smart-file-organizer
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

<sub>macOS/Linux equivalent: `python3.12 -m venv .venv && source .venv/bin/activate`, then the same `pip install` and `python app.py`. You can also `pip install .` to get the `smart-file-organizer` command.</sub>

## Building the Windows executable and installer

```powershell
python -m pip install -r requirements-dev.txt
python scripts/build_windows.py
```

This builds `dist\SmartFileOrganizer\SmartFileOrganizer.exe` with
PyInstaller and wraps it in `dist\SmartFileOrganizer-Setup-<version>.exe`
with Inno Setup - the same scripts the **Windows build** and **Release**
workflows run. Signing a build locally or in CI is covered in
[RELEASING.md](RELEASING.md).

## Development

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest            # tests use temporary folders only - never your real files
ruff check .
ruff format --check .
```

CI additionally runs a Windows GUI startup smoke test and a `pip-audit` dependency audit. Manual checks that need a real Windows desktop are listed in [docs/WINDOWS_SAFETY_CHECKLIST.md](docs/WINDOWS_SAFETY_CHECKLIST.md).

## Where your data lives

| Item | Location |
|---|---|
| Settings | `%APPDATA%\SmartFileOrganizer\settings.json` |
| History | `%APPDATA%\SmartFileOrganizer\history.sqlite3` |
| Log | `%APPDATA%\SmartFileOrganizer\app.log` |

Set `SFO_DATA_DIR` to use a different folder.

## Status

Version `0.1.0`: the installer and signed-release pipeline are in place
(see [RELEASING.md](RELEASING.md)); a release cut from a `v0.1.0` tag requires
maintainer signing secrets, so unsigned continuous builds stay clearly
labelled as such in workflow logs. The core logic is covered by an automated
test suite on Windows, Linux, and macOS runners (including real junction,
process-kill and crash-recovery tests on Windows CI); most of the manual
Windows safety checklist is now automated, with FAT32/SMB media checks and
the packaged-installer desktop walkthrough still tracked in
[docs/WINDOWS_SAFETY_CHECKLIST.md](docs/WINDOWS_SAFETY_CHECKLIST.md). Honest,
specific status - no surprises, just like the app.

## License

**Free to use, study, modify, and fork - never to sell, and never to pass off as your own.**

Smart File Organizer is source-available under the [Smart File Organizer License](LICENSE). Anyone may use, copy, modify, and redistribute it free of charge with attribution. Selling it (or any fork of it), claiming authorship, impersonating the author, or using the name and logo to imply official status is prohibited.

---

<div align="center">
<sub>Built with Python & CustomTkinter · Runs 100% locally · Your files stay yours</sub>
</div>
