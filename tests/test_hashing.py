"""Optional SHA-256 content verification for moves, undo and history."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from pathlib import Path

import pytest

from smart_file_organizer.config import Settings, settings_from_dict
from smart_file_organizer.core.hashing import (
    FileChangedDuringHashError,
    HashCancelledError,
    sha256_of_file,
)
from smart_file_organizer.core.models import ScanOptions
from smart_file_organizer.core.organizer import build_plan, execute_plan
from smart_file_organizer.core.scanner import file_identity, scan_folder
from smart_file_organizer.core.undo import undo_batch
from smart_file_organizer.database.db import Database
from smart_file_organizer.database.migrations import MIGRATIONS, SCHEMA_VERSION

from .conftest import make_file, symlinks_supported


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_sha256_of_file_matches_hashlib(workspace: Path) -> None:
    target = make_file(workspace / "a.bin", b"hello\x00world" * 100)
    assert sha256_of_file(target) == _digest(b"hello\x00world" * 100)


def test_expectations_are_checked(workspace: Path) -> None:
    target = make_file(workspace / "a.bin", b"data")
    stats = os.lstat(target)
    digest = sha256_of_file(
        target,
        expected_size=stats.st_size,
        expected_modified_ns=stats.st_mtime_ns,
        expected_file_id=file_identity(stats, target),
    )
    assert digest == _digest(b"data")
    with pytest.raises(FileChangedDuringHashError):
        sha256_of_file(target, expected_size=999)
    with pytest.raises(FileChangedDuringHashError):
        sha256_of_file(target, expected_modified_ns=stats.st_mtime_ns + 1)


def test_cancellation_is_honoured(workspace: Path) -> None:
    target = make_file(workspace / "a.bin", b"data")
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(HashCancelledError):
        sha256_of_file(target, cancel_event=cancelled)


def test_symlink_is_not_hashed_through(workspace: Path) -> None:
    if os.name == "nt" or not symlinks_supported(workspace):
        pytest.skip("no-follow open is POSIX-only here")
    target = make_file(workspace / "real.bin", b"secret")
    link = workspace / "link.bin"
    link.symlink_to(target)
    with pytest.raises(OSError):
        sha256_of_file(link)


def _organize(workspace: Path, options: ScanOptions, classifier, history, *, verify: bool):
    make_file(workspace / "report.pdf", b"important-data")
    plan = build_plan(scan_folder(workspace, options), classifier)
    return execute_plan(plan, history=history, verify_content_hash=verify)


def test_verified_move_records_digest_and_flag(workspace: Path, options: ScanOptions, classifier, history) -> None:
    outcome = _organize(workspace, options, classifier, history, verify=True)
    assert outcome.success_count == 1
    (operation,) = [op for op in history.list_operations(outcome.batch_id) if op.op_type == "move"]
    assert operation.content_sha256 == _digest(b"important-data")
    assert operation.hash_verified is True
    assert (workspace / "Documents" / "report.pdf").read_bytes() == b"important-data"


def test_unverified_move_records_no_digest(workspace: Path, options: ScanOptions, classifier, history) -> None:
    outcome = _organize(workspace, options, classifier, history, verify=False)
    (operation,) = [op for op in history.list_operations(outcome.batch_id) if op.op_type == "move"]
    assert operation.content_sha256 is None
    assert operation.hash_verified is False


def test_destination_hash_mismatch_is_reported_and_left_in_place(
    workspace: Path, options: ScanOptions, classifier, history, monkeypatch: pytest.MonkeyPatch
) -> None:
    import smart_file_organizer.core.organizer as organizer

    real_hash = organizer.sha256_of_file
    calls = {"count": 0}

    def fake_hash(path, **kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            return "0" * 64  # destination "changed" during the move
        return real_hash(path, **kwargs)

    monkeypatch.setattr(organizer, "sha256_of_file", fake_hash)
    outcome = _organize(workspace, options, classifier, history, verify=True)
    assert outcome.failed_count == 1
    assert "does not match" in outcome.outcomes[0].reason
    # The file was left at the destination for inspection, not hidden.
    assert (workspace / "Documents" / "report.pdf").exists()
    assert not (workspace / "report.pdf").exists()


def _same_metadata_replacement(path: Path, content: bytes) -> None:
    """Rewrite a file keeping inode, size and mtime: metadata cannot tell."""
    assert len(content) == path.stat().st_size
    stats = os.lstat(path)
    path.write_bytes(content)
    os.utime(path, ns=(stats.st_atime_ns, stats.st_mtime_ns))


def test_undo_refuses_content_changed_under_same_metadata(
    workspace: Path, options: ScanOptions, classifier, history
) -> None:
    outcome = _organize(workspace, options, classifier, history, verify=True)
    destination = workspace / "Documents" / "report.pdf"
    _same_metadata_replacement(destination, b"tampered-data!")  # same length as b"important-data"? guard below
    result = undo_batch(outcome.batch_id, history)
    assert result.restored == 0
    assert result.skipped == 1
    assert destination.exists()
    assert not (workspace / "report.pdf").exists()


def test_undo_with_explicit_verification_records_hash(
    workspace: Path, options: ScanOptions, classifier, history
) -> None:
    outcome = _organize(workspace, options, classifier, history, verify=False)
    result = undo_batch(outcome.batch_id, history, verify_content_hash=True)
    assert result.restored == 1
    (operation,) = [op for op in history.list_operations(outcome.batch_id) if op.op_type == "move"]
    assert operation.content_sha256 == _digest(b"important-data")
    assert operation.hash_verified is True
    assert (workspace / "report.pdf").read_bytes() == b"important-data"


def test_settings_round_trip_and_invalid_value() -> None:
    settings = settings_from_dict({"verify_content_hashes": True})
    assert settings.verify_content_hashes is True
    # A hand-edited non-boolean falls back to the safe default (off).
    assert settings_from_dict({"verify_content_hashes": "yes"}).verify_content_hashes is False
    assert Settings().verify_content_hashes is False


def test_schema_v2_migration_preserves_existing_rows(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 2
    path = tmp_path / "old.sqlite3"
    connection = sqlite3.connect(path)
    for statement in MIGRATIONS[0][1]:
        connection.execute(statement)
    connection.execute("PRAGMA user_version = 1")
    connection.execute(
        "INSERT INTO batches (id, kind, root_name, root_path, status, created_at)"
        " VALUES ('b1', 'organize', 'root', '/tmp/root', 'completed', 1.0)"
    )
    connection.execute(
        "INSERT INTO operations (batch_id, op_type, source_path, destination_path, status, created_at)"
        " VALUES ('b1', 'move', '/a', '/b', 'success', 1.0)"
    )
    connection.commit()
    connection.close()

    db = Database(path)
    try:
        assert db.query("PRAGMA user_version")[0][0] == 2
        columns = {row[1] for row in db.query("PRAGMA table_info(operations)")}
        assert {"content_sha256", "hash_verified"} <= columns
        row = db.query("SELECT content_sha256, hash_verified FROM operations")[0]
        assert row["content_sha256"] is None
        assert row["hash_verified"] == 0
    finally:
        db.close()


def test_history_export_includes_content_hash(workspace: Path, options: ScanOptions, classifier, history) -> None:
    from smart_file_organizer.core.export import history_export

    outcome = _organize(workspace, options, classifier, history, verify=True)
    export = history_export(history)
    (row,) = [r for r in export.rows if r["batch_id"] == outcome.batch_id and r["operation"] == "move"]
    assert row["content_sha256"] == _digest(b"important-data")
    assert row["hash_verified"] == 1
    assert "content_sha256" in export.columns
