"""Largest-file discovery built on top of a completed scan."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from smart_file_organizer.core.models import FileEntry, ScanIssue, ScanResult


# Keep the results and scan warnings together in an immutable report.
@dataclass(frozen=True)
class LargeFileReport:
    root: Path
    min_bytes: int
    files: tuple[FileEntry, ...]
    issues: tuple[ScanIssue, ...]
    cancelled: bool

    @property
    def incomplete(self) -> bool:
        """True when some files could not be read or the scan was cancelled."""
        return self.cancelled or bool(self.issues)


def find_large_files(
    scan: ScanResult,
    *,
    min_bytes: int,
    extensions: Iterable[str] = (),
    limit: int | None = None,
) -> LargeFileReport:
    """Return files of at least ``min_bytes``, largest first, optionally filtered by extension."""
    # Accept extensions with or without a leading dot and ignore empty entries.
    wanted = {extension.strip().lower().lstrip(".") for extension in extensions if extension.strip()}
    # An empty extension filter matches every type; size includes the threshold.
    matches = [entry for entry in scan.entries if entry.size >= min_bytes and (not wanted or entry.extension in wanted)]
    # Sort largest first and use the path to make equal-size results predictable.
    matches.sort(key=lambda entry: (-entry.size, entry.relative_path.casefold()))
    # Apply the requested limit after sorting so the largest files are retained.
    if limit is not None:
        matches = matches[:limit]
    # Preserve scan problems and cancellation so callers can identify incomplete results.
    return LargeFileReport(
        root=scan.root,
        min_bytes=min_bytes,
        files=tuple(matches),
        issues=tuple(scan.issues),
        cancelled=scan.cancelled,
    )
