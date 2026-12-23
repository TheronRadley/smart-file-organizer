# Windows safety checklist

These checks use real Windows behavior: file locks, junctions, device names, removable drives, a network
share and killed processes. Most of them run automatically. A short list at the end needs a person.

Report unexpected file changes through GitHub's private security advisory.

## Automated part

The **Windows build** workflow runs it on every pull request, on Windows Server 2022, Windows Server
2025 and Windows 11 (Arm). It installs the app with the installer built from that commit, creates scratch
disks and a network share, and posts the record as a comment on the pull request. A skipped or failed
check is never shown as *Passed*.

| Section | What is checked |
| --- | --- |
| 1. Stop during a scan | Ten stops during a scan of 20,000 files: monitoring stops alone, Start cannot create a second watcher, nothing moves, and the window stays responsive |
| 2. Shutdown during a move | The process is killed at three points of a batch and of its undo, and the window is closed during a batch. Every file is in exactly one place, and the batch can be resumed and undone |
| 3. Occupied destinations | A locked file with the same name is not touched, and the new file is renamed or skipped by rule. A locked source stays put until it is released |
| 4. Junctions and symbolic links | Links inside the folder are counted and never followed. A category folder that is a junction is refused, even if it is swapped in after approval |
| 5. Unusual file names | Spaces, Unicode, emoji and 200+ characters move and undo intact. Trailing dots or spaces and device names are reported and left alone. A destination past the path limit is refused |
| 6. Removable and network volumes | On FAT32, exFAT and SMB: organize, verify, undo, export, and resume after a crash. An occupied name is never overwritten, and there is no copy-and-delete fallback. FAT32 and exFAT batches can be undone after the drive was unplugged |
| 7. Recovery from History | Resume and Undo from the History page, refusal of changed files, retry after a lock is released, plain-language reasons, and matching CSV and JSON exports |
| 8. Interface and lifecycle | Every page, scan, cancel, monitoring, both themes and closing work without a traceback. The installed app closes without leaving a process behind |

The tests are in `tests/test_windows_checklist.py`; some of sections 2, 7 and 8 are in `tests/test_resume.py`,
`tests/test_gui_workflows.py` and `tests/test_startup_smoke.py`. To run them on your own machine,
from an administrator PowerShell (creating disks and a share needs it):

```powershell
.\scripts\checklist_volumes.ps1 | ForEach-Object { $name, $value = $_ -split "=", 2; Set-Item "env:$name" $value }
python scripts/windows_checklist.py --packaged "$env:LOCALAPPDATA\Programs\Smart File Organizer\SmartFileOrganizer.exe"
.\scripts\checklist_volumes.ps1 -Remove
```

The record is written to `checklist-record.md`. All tests use scratch folders and a scratch profile.

### Latest record

23 December 2026, app version `0.1.0.dev0`, commit `e5efdfe`:

| Windows | Build | Processor | Result |
| --- | --- | --- | --- |
| Windows 11 Enterprise 25H2 | 26200.10251 | ARM64, running the x64 app | All 23 checks passed |
| Windows Server 2025 24H2 | 26100.34034 | x64 | All 23 checks passed |
| Windows Server 2022 21H2 | 20348.6019 | x64 | All 23 checks passed |

The first automated run, on the same day, failed on all three. It found that Undo was always refused on
FAT32 and exFAT, that a background thread could wait for the window forever, and that the reason
given for a file in use was wrong when content verification was on. All three are fixed; see the
[changelog](../CHANGELOG.md).

The manual part below has not been done yet.

## Manual part

The automated part uses virtual disks, a share on the same machine, and no human eyes. Do these checks
on a Windows desktop before a release, with a scratch folder and copies of files.

- [ ] **Windows 10.** Hosted test machines do not offer it. Run the automated part there.
- [ ] **Installer window.** Run it by double-clicking. The license, the choice between *me only* and *all
      users*, the shortcut option and the final launch read correctly. Start it again while the app is open:
      it asks you to close the app.
- [ ] **Physical USB stick.** Organize a few files on it, unplug it, plug it back in, and undo.
- [ ] **USB stick unplugged during a move.** Use files you can lose: Windows itself can damage a file or the
      drive's file system here. Plug it back in, open History and press **Resume batch…**. Every file is
      moved, still at its original location, or listed as uncertain.
- [ ] **Network share on another machine.** Organize and undo a few files. Then disconnect the network
      during a batch and check the result as above.
- [ ] **A file larger than 4 GB**, with content verification on. The window stays responsive, and
      **Cancel apply** works while the file is being read.
- [ ] **Appearance.** Every page in both themes, at 100% and at 150% or 200% display scaling. No text is
      cut off, and every button can be reached.
- [ ] **Exports.** Open an exported CSV in Excel: names with accents and emoji are correct.

Record the Windows build, the app version, the date and the outcome of each item. If one fails, keep
`app.log` and the history database, and report them privately.
