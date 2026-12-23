"""Path helpers used by every operation that touches user files.

The helpers here are deliberately conservative: they normalise paths, compare
them against a trusted root (following symbolic links and Windows junctions),
and refuse names that could escape or confuse the filesystem.
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from pathlib import Path

APP_DIR_NAME = "SmartFileOrganizer"
DATA_DIR_ENV_VAR = "SFO_DATA_DIR"
MAX_UNIQUE_ATTEMPTS = 10_000
MAX_NAME_LENGTH = 120

_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
)


class UnsafePathError(ValueError):
    """Raised when a path would escape its trusted root or is otherwise unsafe."""


def app_data_dir() -> Path:
    """Return the per-user directory used for settings, the database and logs.

    ``SFO_DATA_DIR`` overrides the location (used by the test-suite and portable installs).
    """
    override = os.environ.get(DATA_DIR_ENV_VAR)
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / APP_DIR_NAME


def normalise(path: Path | str) -> str:
    """Return a case-normalised, symlink-resolved absolute string for comparisons."""
    return os.path.normcase(os.path.realpath(os.fspath(path)))


def is_within(path: Path | str, root: Path | str) -> bool:
    """Return True when ``path`` is ``root`` or lies inside it (after resolving links)."""
    return _resolved_within(normalise(path), normalise(root))


def _resolved_within(candidate: str, base: str) -> bool:
    if candidate == base or candidate.startswith(base.rstrip(os.sep) + os.sep):
        return True
    # POSIX may use a case-insensitive volume, while normcase() is a no-op.
    # A folded match is only a hint; the existing directory must be the same object.
    test_path, test_root = candidate.casefold(), base.casefold()
    if sys.platform == "darwin":
        test_path, test_root = unicodedata.normalize("NFD", test_path), unicodedata.normalize("NFD", test_root)
    if test_path != test_root and not test_path.startswith(test_root.rstrip(os.sep) + os.sep):
        return False
    prefix = Path(*Path(candidate).parts[: len(Path(base).parts)])
    try:
        return os.path.samefile(prefix, base)
    except OSError:
        return False


def ensure_within(path: Path | str, root: Path | str) -> Path:
    """Return ``path`` as a Path, or raise :class:`UnsafePathError` if it escapes ``root``."""
    if not is_within(path, root):
        raise UnsafePathError(f"Path is outside the selected folder: {path}")
    return Path(path)


def _system_roots() -> tuple[Path, ...]:
    """Directories that must never be organized, watched, or scanned for moves."""
    if os.name == "nt":
        drive = os.environ.get("SYSTEMDRIVE", "C:")
        candidates = [
            os.environ.get("SYSTEMROOT", rf"{drive}\Windows"),
            os.environ.get("PROGRAMFILES", rf"{drive}\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", rf"{drive}\Program Files (x86)"),
            os.environ.get("PROGRAMDATA", rf"{drive}\ProgramData"),
        ]
    else:
        candidates = [
            "/etc",
            "/private/etc",
            "/usr",
            "/bin",
            "/sbin",
            "/lib",
            "/lib64",
            "/boot",
            "/proc",
            "/sys",
            "/dev",
            "/System",
            "/Library",
        ]
    return tuple(Path(candidate) for candidate in candidates if candidate)


def protected_root_reason(path: Path | str) -> str | None:
    """Return why ``path`` is a protected location, or None when it is not.

    A location is protected when it is a filesystem or drive root, or when it
    is (or is inside) an operating-system directory or the active app data
    folder. Every scan or move rooted at one of these locations is refused.
    """
    candidate = Path(os.path.abspath(os.fspath(path)))
    if candidate.parent == candidate:
        return "a drive or filesystem root"
    if is_within(candidate, app_data_dir()):
        return "the application data folder"
    resolved = normalise(candidate)
    for system_root in _system_roots():
        protected = normalise(system_root)
        if _resolved_within(resolved, protected):
            return f"the system folder '{system_root}'"
    return None


def is_link_like(path: Path | str) -> bool:
    """True for symbolic links and (on Windows) junctions."""
    if os.path.islink(path):
        return True
    is_junction = getattr(os.path, "isjunction", None)
    return bool(is_junction and is_junction(path))


def win32_name_problem(name: str) -> str | None:
    """Why Windows would open something else when asked for ``name``, or None when it is safe.

    Such names can exist (Linux, WSL and network shares create them), but ordinary
    Windows calls drop trailing dots and spaces and send reserved names to a device.
    Moving one by path could therefore move its neighbour instead.
    """
    if name != name.rstrip(". "):
        return "Windows ignores the dot or space at the end of this name, so it could be mistaken for another file"
    if name.split(".")[0].rstrip(" ").upper() in _RESERVED_NAMES:
        return "This name is reserved by Windows for a device"
    return None


def validate_name(name: str) -> str:
    """Return ``name`` if it is a safe single path component, else raise UnsafePathError."""
    cleaned = name
    if not cleaned or cleaned.strip() != cleaned or cleaned in {".", ".."}:
        raise UnsafePathError("A folder name cannot be empty, '.' or '..', or start/end with spaces.")
    if _INVALID_NAME_CHARS.search(cleaned):
        raise UnsafePathError(f"'{cleaned}' contains characters that are not allowed in folder names.")
    if cleaned != cleaned.rstrip(". "):
        raise UnsafePathError(f"'{cleaned}' cannot end with a dot or a space.")
    if cleaned.split(".")[0].upper() in _RESERVED_NAMES:
        raise UnsafePathError(f"'{cleaned}' is a reserved name on Windows.")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise UnsafePathError("Folder names must be at most 120 characters.")
    return cleaned


def sanitize_name(name: str, fallback: str = "Other") -> str:
    """Turn arbitrary text (such as a file extension) into a safe folder name."""
    cleaned = _INVALID_NAME_CHARS.sub("_", name.strip()).rstrip(". ")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    if cleaned.split(".")[0].upper() in _RESERVED_NAMES:
        cleaned = "_" + cleaned
    return cleaned[:MAX_NAME_LENGTH]


def unique_path(target: Path) -> Path:
    """Return ``target`` if free, otherwise ``'name (2).ext'``, ``'name (3).ext'``, and so on."""
    if not os.path.lexists(target):
        return target
    stem, suffix = target.stem, target.suffix
    for number in range(2, MAX_UNIQUE_ATTEMPTS):
        candidate = target.with_name(f"{stem} ({number}){suffix}")
        if not os.path.lexists(candidate):
            return candidate
    raise FileExistsError(f"No free name found for {target}")
