"""Folder scanning with cancellation, exclusions and graceful error handling.

The scanner never follows symbolic links or Windows junctions, and it verifies
that every directory it descends into still resolves inside the selected root.
"""

from __future__ import annotations

import ctypes
import fnmatch
import logging
import os
import stat
from collections.abc import Callable
from pathlib import Path

from smart_file_organizer.core.boundary import is_reparse_entry, storage_identity
from smart_file_organizer.core.cancellation import Cancellation
from smart_file_organizer.core.classifier import Classifier, extension_of
from smart_file_organizer.core.models import (
    FileEntry,
    ScanIssue,
    ScanOptions,
    ScanProgress,
    ScanResult,
)
from smart_file_organizer.utils.paths import (
    app_data_dir,
    is_link_like,
    is_within,
    protected_root_reason,
    win32_name_problem,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[ScanProgress], None]
PROGRESS_INTERVAL = 200
_WINDOWS_SHARING_ERRORS = frozenset({32, 33})  # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
_WINDOWS_PATH_LIMIT = 260  # MAX_PATH, unless the system and the program both opt out of it


class ScanError(OSError):
    """The selected folder cannot be scanned at all."""


def scan_folder(
    root: Path | str,
    options: ScanOptions,
    classifier: Classifier | None = None,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: Cancellation | None = None,
) -> ScanResult:
    """Scan ``root`` and return every regular file found.

    Raises :class:`ScanError` when the root is missing, not a directory, or a
    symbolic link. Errors inside the tree are collected as ``issues`` instead.
    """
    root_path = Path(os.path.abspath(os.fspath(root)))
    protected = protected_root_reason(root_path)
    if protected is not None:
        raise ScanError(
            f"'{root_path}' is {protected}, which is protected. "
            "Choose a user folder such as Documents or Downloads instead."
        )
    if is_link_like(root_path):
        raise ScanError(f"'{root_path}' is a symbolic link. Choose the real folder instead.")
    try:
        root_stats = root_path.lstat()
    except OSError as exc:
        raise ScanError(f"Cannot scan '{root_path}': {describe_os_error(exc)}.") from exc
    if not stat.S_ISDIR(root_stats.st_mode) or is_reparse_entry(root_stats):
        raise ScanError(f"'{root_path}' is not a plain folder.")
    root_id = storage_identity(root_stats)
    data_dir = app_data_dir()

    active_classifier = classifier or Classifier()
    excluded_folders = {name.casefold() for name in options.excluded_folders}
    patterns = tuple(pattern.casefold() for pattern in options.excluded_patterns)

    result = ScanResult(
        root=root_path,
        options=options,
        entries=[],
        folders_scanned=1,
        skipped_links=0,
        skipped_excluded=0,
        skipped_other=0,
        issues=[],
        root_identity=root_id,
    )

    pending_dirs: list[tuple[Path, str]] = [(root_path, "")]
    while pending_dirs:
        if cancel_event is not None and cancel_event.is_set():
            result.cancelled = True
            return result
        directory, prefix = pending_dirs.pop()
        try:
            directory_stats = directory.lstat()
            if directory == root_path and storage_identity(directory_stats) != root_id:
                raise ScanError("The selected folder changed during the scan.")
            if is_reparse_entry(directory_stats) or not is_within(directory, root_path):
                result.skipped_links += 1
                continue
            if is_within(directory, data_dir):
                result.skipped_excluded += 1
                continue
            with os.scandir(directory) as iterator:
                children = sorted(iterator, key=lambda child: child.name)
        except ScanError:
            raise
        except OSError as exc:
            result.issues.append(ScanIssue(str(directory), describe_os_error(exc)))
            continue

        for child in children:
            if cancel_event is not None and cancel_event.is_set():
                result.cancelled = True
                return result
            relative = f"{prefix}{child.name}"
            child_path = Path(child.path)

            if _is_link(child):
                result.skipped_links += 1
                continue

            if os.name == "nt" and (problem := win32_name_problem(child.name)):
                result.issues.append(ScanIssue(str(child_path), problem))
                continue

            if child.is_dir(follow_symlinks=False):
                if (
                    child.name.casefold() in excluded_folders
                    or _matches(child.name, patterns)
                    or is_within(child_path, data_dir)
                ):
                    result.skipped_excluded += 1
                    continue
                if not is_within(child_path, root_path):
                    # Defence in depth: a reparse point we failed to recognise.
                    result.skipped_links += 1
                    continue
                result.folders_scanned += 1
                if options.recursive:
                    pending_dirs.append((child_path, f"{relative}/"))
                continue

            if child.is_file(follow_symlinks=False):
                if _matches(child.name, patterns):
                    result.skipped_excluded += 1
                    continue
                try:
                    stats = child.stat(follow_symlinks=False)
                except OSError as exc:
                    result.issues.append(ScanIssue(str(child_path), describe_os_error(exc)))
                    continue
                if is_reparse_entry(stats):
                    result.skipped_links += 1
                    continue
                if not stat.S_ISREG(stats.st_mode):
                    result.skipped_other += 1
                    continue
                result.entries.append(_make_entry(child_path, relative, child.name, stats, active_classifier))
                if progress is not None and len(result.entries) % PROGRESS_INTERVAL == 0:
                    progress(ScanProgress(len(result.entries), result.folders_scanned, str(child_path)))
                continue

            result.skipped_other += 1

    result.entries.sort(key=lambda entry: entry.relative_path.casefold())
    if progress is not None:
        progress(ScanProgress(len(result.entries), result.folders_scanned, str(root_path)))
    logger.info(
        "Scanned %s: %d files, %d folders, %d issues",
        root_path.name,
        len(result.entries),
        result.folders_scanned,
        len(result.issues),
    )
    return result


def describe_os_error(exc: OSError) -> str:
    """User-facing description of a filesystem error (no stack traces)."""
    if getattr(exc, "winerror", None) in _WINDOWS_SHARING_ERRORS:
        return "In use by another program"
    if isinstance(exc, PermissionError):
        # Opening a file, unlike moving one, does not say which of the two it was.
        unknown = os.name == "nt" and getattr(exc, "winerror", None) is None
        return "Access denied, or in use by another program" if unknown else "Access denied"
    if isinstance(exc, FileNotFoundError):
        longest = max(len(str(path or "")) for path in (exc.filename, exc.filename2))
        if os.name == "nt" and longest >= _WINDOWS_PATH_LIMIT:
            return "Not found, or its path is too long for this Windows configuration"
        return "No longer exists"
    return exc.strerror or "Unknown filesystem error"


def _is_link(child: os.DirEntry[str]) -> bool:
    if child.is_symlink():
        return True
    is_junction = getattr(child, "is_junction", None)
    return bool(is_junction and is_junction())


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    folded = name.casefold()
    return any(fnmatch.fnmatchcase(folded, pattern) for pattern in patterns)


def _make_entry(path: Path, relative: str, name: str, stats: os.stat_result, classifier: Classifier) -> FileEntry:
    creation: float | None
    if hasattr(stats, "st_birthtime"):
        creation = stats.st_birthtime
    elif os.name == "nt":
        creation = stats.st_ctime  # On Windows st_ctime is the creation time.
    else:
        creation = None
    return FileEntry(
        path=path,
        relative_path=relative,
        name=name,
        extension=extension_of(name),
        size=stats.st_size,
        modified_ns=stats.st_mtime_ns,
        created_ts=creation,
        file_id=file_identity(stats, path),
        category=classifier.category_for_name(name),
    )


def file_identity(stats: os.stat_result, path: Path | str | None = None) -> str | None:
    """Stable identifier for a file's storage object, used to detect replacement.

    On POSIX and on Windows ``os.lstat()`` results, ``st_dev`` and ``st_ino``
    identify the underlying file object. On Windows, ``os.DirEntry.stat()``
    populates its result from ``WIN32_FIND_DATA`` where ``st_ino`` is zero; when
    ``path`` is supplied, this function queries ``os.lstat(path)`` (and, if
    needed on Windows, ``GetFileInformationByHandle``) so hard links and file
    replacements are still detected reliably. Returns ``None`` only when the
    underlying filesystem genuinely provides no file identifier.
    """
    if stats.st_ino:
        return f"{stats.st_dev}:{stats.st_ino}"
    if path is None:
        return None
    try:
        full_stats = os.lstat(path)
    except OSError:
        full_stats = None
    if full_stats is not None and full_stats.st_ino:
        return f"{full_stats.st_dev}:{full_stats.st_ino}"
    if os.name == "nt":
        return _windows_handle_identity(path)
    return None


def file_ids_follow_location(path: Path | str) -> bool:
    """Whether moving a file on this volume gives it a new ID.

    FAT32 and exFAT, the usual formats of USB sticks and memory cards, derive the ID
    from the position of the directory entry. NTFS and ReFS keep it for the life of
    the file. False when the volume cannot be queried, which keeps ID checks strict.
    """
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    volume, filesystem = ctypes.create_unicode_buffer(32_768), ctypes.create_unicode_buffer(261)
    return bool(
        windll.kernel32.GetVolumePathNameW(ctypes.c_wchar_p(os.fspath(path)), volume, len(volume))
        and windll.kernel32.GetVolumeInformationW(volume, None, 0, None, None, None, filesystem, len(filesystem))
        and "FAT" in filesystem.value.upper()
    )


class _ByHandleFileInformation(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", ctypes.c_uint32),
        ("ftCreationTimeLow", ctypes.c_uint32),
        ("ftCreationTimeHigh", ctypes.c_uint32),
        ("ftLastAccessTimeLow", ctypes.c_uint32),
        ("ftLastAccessTimeHigh", ctypes.c_uint32),
        ("ftLastWriteTimeLow", ctypes.c_uint32),
        ("ftLastWriteTimeHigh", ctypes.c_uint32),
        ("dwVolumeSerialNumber", ctypes.c_uint32),
        ("nFileSizeHigh", ctypes.c_uint32),
        ("nFileSizeLow", ctypes.c_uint32),
        ("nNumberOfLinks", ctypes.c_uint32),
        ("nFileIndexHigh", ctypes.c_uint32),
        ("nFileIndexLow", ctypes.c_uint32),
    ]


def _windows_handle_identity(path: Path | str) -> str | None:
    """Read volume serial number and 64-bit file index from a Win32 file handle."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    kernel32 = windll.kernel32
    share_all = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    flags = 0x02000000 | 0x00200000  # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT

    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    create_file.restype = ctypes.c_void_p

    get_info = kernel32.GetFileInformationByHandle
    get_info.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ByHandleFileInformation)]
    get_info.restype = ctypes.c_int

    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_int

    invalid_handle = ctypes.c_void_p(-1).value
    handle = create_file(os.fspath(path), 0, share_all, None, open_existing, flags, None)
    if handle is None or handle == invalid_handle:
        return None
    try:
        info = _ByHandleFileInformation()
        if not get_info(handle, ctypes.byref(info)):
            return None
        file_index = (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow)
        if not file_index:
            return None
        return f"{int(info.dwVolumeSerialNumber)}:{file_index}"
    finally:
        close_handle(handle)
