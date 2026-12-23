# Windows safety checklist

Run this before a release. Most sections are now covered by automated tests
that run on `windows-latest` in CI (`tests/test_windows_safety_checklist.py`,
plus the race suites); those items are marked with the test that proves them
and do not need manual repetition. What remains manual is marked clearly:
real USB/network filesystems, the packaged installer on a real desktop, and
soak repetitions. Anything that behaves differently from the Expected line
is a safety bug: report it through GitHub's private security advisory with
`app.log` and the history database attached, never files from real folders.

## Preparation

1. Use the packaged build (`SmartFileOrganizer.exe`) or the installer from the
   build workflow for manual items, so the frozen executable and its bundled
   Tcl/Tk are what you test. Source runs do not count for manual items.
2. Create a scratch folder, for example `C:\SFO-Test`, with a mix of files: a
   few documents, images, an archive, a file with a long name (200+
   characters), a file with spaces and Unicode in its name, an empty file,
   and a file larger than 4 GB if the disk allows it.
3. Open the application data folder (`%APPDATA%\SmartFileOrganizer`) so you
   can inspect `history.sqlite3`, `settings.json` and `app.log` afterwards.

## 1. Stop during a scan

Automated: `test_checklist1_cancellation_stops_batch_between_files`,
`test_checklist1_watcher_poll_with_cancel_set_moves_nothing`,
`test_checklist1_watcher_thread_stops_cleanly` (Windows CI included).

- [x] Cancellation stops a batch between files: no file after the stop point
      is started, and a cancelled watcher poll moves nothing.
- [x] A real watcher thread stops cleanly (`is_thread_alive` false, status
      *Stopped*), still-stopping watchers refuse a second start, and a stopped
      watcher moves nothing new.
- [ ] Manual soak (optional): repeat the thread stop 10 times over a folder
      with tens of thousands of files and confirm the History count does not
      grow unexpectedly and no file appears in two places.

## 2. Shutdown during a move

Automated: `test_checklist2_killed_mid_batch_loses_nothing_and_resumes`
spawns a child process, kills it while the second of three moves is blocked
mid-operation, then verifies restart recovery and resume on the same
database. This runs on Windows CI too.

- [x] Kill during a move: batch marked `interrupted` on restart, the blocked
      operation marked `interrupted`, every file found at its written
      location, none lost.
- [x] Resume finishes the interrupted move; every recorded operation ends
      `success` with its file at the destination.
- [ ] Manual: expand a large batch in the packaged build, close the window
      mid-move and/or kill the process from Task Manager, restart, and
      confirm Recovery guidance and Resume behave as above on real files.

## 3. Occupied destinations

Automated: `test_checklist3_occupied_destination_*`.

- [x] Occupied destination with rename: incoming file becomes `name (2).ext`;
      the existing file's contents are unchanged.
- [x] Occupied destination with skip: incoming file left in place, reported
      skipped, existing file unchanged.

## 4. Junctions and symbolic links

Automated: `test_checklist4_symlink_file_and_dir_are_never_followed`,
`test_checklist4_destination_folder_as_link_is_refused`, and on Windows
`test_checklist4_junction_is_never_followed` (creates a real junction with
`mklink /J`; runs on `windows-latest`).

- [x] Symlink to a file outside and symlink to a folder outside are counted
      as skipped links, never followed, and nothing outside the selected
      folder is created, moved or deleted.
- [x] A destination category folder that is a link/junction is refused and
      nothing is written through it.
- [x] On Windows, a real junction inside the scanned folder is skipped the
      same way (asserted in CI; confirm the test is not skipped in the
      windows-latest job output for the release you are signing off).

## 5. Unusual file names

Automated: `test_checklist5_unusual_names_*`,
`test_checklist5_empty_and_sparse_over_4gb_files_*`,
`test_checklist5_near_limit_path_*`.

- [x] Spaces, Unicode, emoji, 200-character names, trailing dots/spaces and
      dotted names move intact with their exact names, or the OS itself
      refuses to create them (reserved device names such as `CON.txt` on
      Windows fall in this group: such a file cannot exist to be scanned).
- [x] An empty file and a sparse file larger than 4 GB move intact
      (size and head/tail bytes verified) without being copied.
- [x] A file near common path-length limits moves intact where the OS
      permits creating it; where it does not, creation fails before the app
      ever sees the file.

## 6. Filesystems without hard-link support

Partly automated: simulated link failure is covered in
`tests/test_adversarial_safety.py` (cross-volume failure leaves the source
untouched on every platform; on Windows the rename fallback also fails
closed) and in `tests/test_fileops.py` (no-overwrite rename). The physical
media checks cannot be automated in CI.

- [x] Simulated hard-link failure: POSIX refuses and leaves the source in
      place; Windows uses its non-replacing rename and never overwrites.
- [ ] Manual: repeat a small organize on a FAT32/exFAT USB stick. Expected:
      moves use the non-replacing rename, never overwrite, and any failure
      leaves the source in place with the reason shown in History.
- [ ] Manual: repeat on a network share (SMB). Same expectations. If any
      failure mentions a kept copy at the destination, confirm both paths in
      the message exist and that following the advice resolves it without
      data loss.

## 7. Recovery from History

Automated: `test_checklist7_undo_refuses_changed_file_then_completes_after_fix`,
`test_checklist7_partially_undone_batch_completes_on_second_run`,
`test_checklist7_exports_round_trip_non_ascii_paths`, plus
`tests/test_recovery.py` and `tests/test_resume.py`.

- [x] Every failure above explains itself in the Error / reason column with
      no stack trace (asserted across the suites).
- [x] Undo reverses a completed batch, refuses a batch whose files changed
      afterwards while changing nothing, and a partially undone batch
      completes by running Undo again.
- [x] Resume finishes interrupted/failed moves and retries part-finished
      undo (see section 2 and `tests/test_resume.py`).
- [x] CSV and JSON history exports round-trip, including non-ASCII paths.

## 8. Interface and lifecycle

Automated: the Windows GUI startup smoke test (`tests/test_startup_smoke.py`
with `SFO_REQUIRE_GUI=1`) creates the real window on `windows-latest` and
fails instead of skipping; the watcher thread test in section 1 covers
clean thread exit.

- [ ] Manual: install from the signed installer on a clean Windows 10/11
      desktop, walk every page, start and cancel a scan, start and stop
      monitoring, switch the theme, and close the window. Expected: no
      crash, no frozen window, no modal left behind, and no unhandled
      traceback in `app.log`.
- [ ] Manual: confirm monitoring stops when the window is closed (no
      `SmartFileOrganizer.exe` process remains in Task Manager) and that
      uninstalling leaves `%APPDATA%\SmartFileOrganizer` data in place.

## Recording a run

Automated sections: record the CI run (workflow, run id, date, app version)
that exercised `windows-latest`; the junction test must show as passed, not
skipped, for section 4 to count as covered on Windows.

Manual sections: note the Windows build, app version, date, and outcome per
item below the unchecked boxes. Where an item fails, keep `app.log` and the
history database and report them privately.

Sign-off:

- Automated (CI windows-latest): version ______ run ______ date ______
- FAT32/exFAT USB (section 6): ______ date ______
- SMB share (section 6): ______ date ______
- Packaged installer walkthrough (section 8): ______ date ______

## Automated race coverage (all platforms, CI)

The following are covered by deterministic tests on Windows, Linux, and
macOS and do not need manual repetition:

- Source replaced before linking, after linking, and before unlinking
  (`tests/test_fileops.py`)
- Destination folder swapped for a symlink during journaling
  (`tests/test_adversarial_safety.py`)
- Automation approving a same-name, same-size, same-timestamp replacement,
  and the content-hash equivalent in `tests/test_hashing.py`
- Competing destination creation, cross-volume failure, shutdown with
  active workers, content-hash undo refusal, and resumable recovery
  (`tests/test_resume.py`)
- Real process kill mid-batch with restart recovery and resume
  (`tests/test_windows_safety_checklist.py`, section 2)
