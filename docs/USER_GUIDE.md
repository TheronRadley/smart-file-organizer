# User Guide

This guide walks through each page of Smart File Organizer. For the reasons behind the
safety rules, read [SAFETY.md](SAFETY.md).

## Starting the app

- **Installer:** run `SmartFileOrganizer-<version>-setup.exe`, then start the app from the Start menu.
  It installs for your user account without administrator rights; the first window also offers to
  install for all users. Close the app before updating or uninstalling: the installer waits for
  that instead of interrupting a move.
- **Portable build:** unpack the ZIP and run `SmartFileOrganizer.exe`.
- **From source:** `python app.py`, from the project folder, inside your virtual environment.
  See [Quick start](../README.md#quick-start) for Python and Tcl/Tk prerequisites.

Uninstalling keeps your settings and history, because the history is the only record that can undo
past moves. To remove them too, delete `%APPDATA%\SmartFileOrganizer` afterwards.

The sidebar lists the pages: Dashboard, Organize Files, Duplicate Finder, Large Files, Automation,
History, Settings and About. The app opens in the dark theme unless you change it in Settings.

## Scanning a folder

Most pages work from a *scan* of one folder. Choose the folder with the folder picker, then scan.
You can cancel a scan at any time; the results shown are then marked incomplete.

- **Include subfolders** controls whether the scan goes into nested folders (set in Settings
  as the default, and changeable on the page).
- Hidden files, temporary files and common junk (`.*`, `*.tmp`, `*.part`, `*.crdownload`, `~$*`,
  `desktop.ini`, `Thumbs.db`) are excluded by default, along with the folders `.git`,
  `node_modules`, `__pycache__`, `.venv` and `venv`. Change these lists in Settings.
- Detected symbolic links and junctions are skipped. The active app data folder is excluded.
- Unreadable items are reported as issues with a plain-language reason. The scan keeps going.

## Dashboard

Shows real figures from the most recent scan and from your history: file counts and sizes,
category distribution, the largest files in the current scan, and recent batches. Nothing on this
page is sample data.

## Organize Files

1. Choose a folder and scan it.
2. In **Preview & apply**, choose a mode (**By file type**, **By extension**, or **By modified month**)
   and a collision rule. Settings provides the initial defaults, category folders, and exclusions.
3. On that tab, press **Build preview**. Every file gets a row with its status:
   - *ready*: will be moved to the shown destination, possibly with a new name;
   - *skipped*: left where it is, with the reason (for example, already in the right place, in a
     disabled category, or the file is inside an organized folder).
4. Select the rows to move on **Preview & apply**. **Select all ready** selects every ready row.
   The search, extension, and size filters on **Files** affect that list only, not the move selection.
5. Press **Dry run** to see the result without changing anything. A dry run writes nothing to
   History and creates no folders.
6. Select the rows you want, press **Apply selected…**, and confirm. Each file is moved one at a time,
    and the outcome for each is shown as success, skipped or failed.

**Collisions.** If a file with the same name already exists at the destination, the default
(*rename*) proposes `name (2).ext`, `name (3).ext`, and so on. The other option is *skip*. If another
program takes a name after you have previewed it, rebuild the preview before applying that move.

**Partial batches.** If some moves fail, the batch finishes as *partial*. The files that succeeded
stay moved, and the failures explain why. Fix the cause (for example, close the program that has the
file open), then use **Resume batch…** in *History* or organize again from a fresh scan.

**Cancelling.** Press **Cancel apply** on **Preview & apply**. The current file operation can finish;
files already moved stay moved. The batch is recorded as *cancelled* unless there is an unresolved
outcome that needs recovery. **Resume batch…** in *History* continues it later.

**Checking contents.** With **Verify file contents when moving (SHA-256)** turned on in Settings, the app
reads each file before and after its move and compares the two. A difference means that another program
changed the file, or the drive returned other data. The move stays in place, and the file is reported
here and in History. Verification makes moves slower, because every file is read twice.

## Duplicate Finder

Press **Find duplicates** after scanning. The tool groups files by size first, then compares a
partial hash, then a full SHA-256 hash. Only files with identical content are listed as duplicates.

- The report shows each group, the copies in it, and the space that could be recovered.
- Hard links to the same data count once.
- Files that change while being read are left out and listed as issues.
- **The app never deletes duplicates.** Decide what to remove yourself, in Explorer.
- **Open file location** opens the selected file's folder in Explorer.
- **Mark / unmark for review** flags files you want to look at later. It changes nothing on disk.
- **Copy review list** copies the flagged files' paths to the clipboard.
- **Export report…** writes the whole duplicate report to a CSV or JSON file you choose. Nothing
  is deleted by exporting; use the report to decide what to remove yourself.

**Export scan…** on the *Organize Files* page writes the current scan result (every file with its
category, size and modification time, plus the issues found) to CSV or JSON.

## Large Files

Set a minimum size (the default comes from Settings) and optional extensions such as `mkv, iso, zip`,
then press **Scan folder**. Results are sorted largest first. If the scan was cancelled or some
items could not be read, the list is marked *incomplete*. Like duplicates, this page only reports
files; it never deletes them.

Select a file and use **Open containing folder** to see it in Explorer.

## Automation (folder monitoring)

Automation watches folders you add and handles new or changed files once they stop changing.

1. Press **Add folder…** and choose a folder. Tick **Include subfolders** if you want nested folders watched.
2. Press **Start monitoring**. The status shows Running, Paused or Stopped.
3. Files are only considered after their size and modification time have been stable for about
   10 seconds, and the folder is checked about every 5 seconds.
4. By default the watcher is in **preview mode**: stable files appear under *Waiting for approval*.
   **Apply waiting files…** applies the displayed list, not new arrivals. Changed files and occupied
   destinations are skipped and need a fresh approval. Editing watcher rules clears old approvals.
5. **Organize automatically (no preview)** is off by default. Turning it on asks for confirmation.
   With it on, stable files are moved without asking, under the same collision, exclusion and
   revalidation rules. The app records move intent before applying it. See *History* for undo and recovery.
6. **Pause** and **Resume** keep the folder list. **Stop** ends monitoring. **Remove selected** removes a folder.
   Stop signals all watchers immediately without blocking the window. A file operation already in
   progress can finish; *Stopping* changes to *Stopped* once the worker has exited. Start won't
   launch another worker while that folder is still stopping.
7. Monitoring only runs while the app is open. Closing the app stops it.

The activity log on the page lists what the watcher did during this session.

## History

Every real organize operation is listed as a batch, with its status (*completed*, *partial*,
*cancelled*, *interrupted* or *undone*). Select a batch to see each operation with its
source, destination, content check and **Error / reason**. Approved files that were never started are
listed as *Not started*. Dry runs are not recorded.

- **Resume batch…** finishes a batch that a crash, a cancellation or a failed move left incomplete. It
  first shows what it will do with each file:
  - Approved files that were not moved yet are moved, after the same checks as the first time.
  - A move that happened but wasn't recorded is recorded, so Undo can reverse it.
  - A file that changed since your approval, or whose destination is now occupied, is skipped. Scan again
    to organize it.
  - A file whose location is uncertain is left alone and listed.

  If the batch was being undone, Resume finishes the undo. If its folder is missing, for example because
  a USB stick is unplugged, Resume changes nothing. Batches made by Automation keep no waiting list:
  monitoring picks up the remaining files itself.
- **Undo batch…** reverses a batch. Undo is guarded:
  - It checks the recorded files it would move back. If any fails preflight because it was edited,
    renamed, moved or deleted, or its original location is occupied, **Undo is refused** and the
    page lists the reasons. No files are changed when preflight fails.
  - If the files were verified when they were moved, Undo compares their contents again.
  - Undoing an incomplete batch also drops its waiting files, so it can't be resumed afterwards.
  - Undo can be partial if a file changes after preflight or you close the app while it runs. It
    removes only empty folders it can verify this batch created.
- **Recovery guidance…** shows unresolved moves and restores, even if a batch was previously
  marked completed. For each recorded path it says whether the file is verified, missing, or
  unverified. If a move wasn't recorded, Undo cannot reverse it until **Resume batch…** has recorded
  it. If either path is uncertain,
  check both before retrying or deleting anything. See [Safety](SAFETY.md#if-something-goes-wrong).
- **Export history…** writes every recorded batch and operation to a CSV or JSON file you choose.
  CSV is written as UTF-8 with a byte order mark so spreadsheet applications read non-ASCII paths.
  Exporting does not change history. A new report won't replace a file that appears at its path;
  replacing an existing file requires explicit confirmation.
- **Clear history…** deletes records only, not files. You cannot clear history while moves or
  restores are running. Clearing it removes the ability to undo or get guidance for those batches.
- **Refresh** reloads the list.

## Settings

- **Theme:** dark (default) or light.
- **Collision rule:** rename (default) or skip.
- **Organize by:** type, extension or date.
- **Include subfolders by default**.
- **Verify file contents when moving (SHA-256):** off by default. See [Organize Files](#organize-files).
- **Excluded folders and patterns**, one per line. Empty lists fall back to the defaults.
- **Category folders:** the destination name for each category.
- **Disabled categories:** categories that are never moved.
- **Extension overrides:** assign a specific extension to a category.
- **Large-file minimum (MB)** and **watch interval** for monitoring.
- **Save settings** writes `settings.json`. **Restore defaults…** keeps the monitored folder list,
  resets other options, and switches active watchers back to preview mode.
- **Open data folder** opens the folder holding settings, history and the log.

Settings are saved in your user profile, normally `%APPDATA%\SmartFileOrganizer\`. This folder
(or `SFO_DATA_DIR` if you set it) is excluded from scans and can't be organized.

## About

Shows the version, the license, the known limits listed in the app, and links to these documents.

## Where things are stored

| File | Purpose |
| --- | --- |
| `settings.json` | Your settings. Safe to delete; defaults return on next start. |
| `history.sqlite3` | Batch and operation history. Clearing it in the app is the supported way to empty it. |
| `app.log` | Diagnostic log (rotating). Share it when reporting a bug, after removing personal names. |

If the history database is damaged, it is renamed to `history.corrupt-<timestamp>.sqlite3` and a new
one is started. Your files are not affected.

## Troubleshooting

- **A file is reported because of its name**: Windows cannot reliably open names that end in a dot or a
  space, or reserved names such as `CON.txt`. They are left where they are; rename them first.
- **"Undo refused"**: read the reasons and check both paths before changing anything. Use
  **Recovery guidance…** if the app could not record a move or restore outcome.
- **Preview looks out of date**: scan again. A preview is a snapshot, and every move is re-checked before it runs.
- **A file is skipped as "in the way"**: a file or link exists where a destination folder should be.
  Rename or move that item, then rebuild the preview.
- **Nothing happens in Automation**: check the folder is in the list and monitoring is Running. Files must
  be stable for about 10 seconds first.
