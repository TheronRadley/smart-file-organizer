"""Persistence of organization batches, operations and scan summaries."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Iterable
from pathlib import Path

from smart_file_organizer.core.models import (
    OP_MOVE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_PENDING,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    UNDO_DONE,
    UNDO_PENDING,
    BatchRecord,
    OperationRecord,
    PlannedMove,
    ScanRecord,
)
from smart_file_organizer.core.operation_guard import history_clear_lock
from smart_file_organizer.database.db import Database


class HistoryRepository:
    """Records and queries operation history. Never touches user files."""

    def __init__(self, database: Database) -> None:
        self._db = database

    # ----- batches -------------------------------------------------------

    def create_batch(
        self,
        kind: str,
        root: Path,
        *,
        dry_run: bool = False,
        root_identity: str | None = None,
        planned: Iterable[PlannedMove] = (),
    ) -> str:
        """Open a batch together with every approved move, so an interrupted batch can be resumed."""
        batch_id = uuid.uuid4().hex
        with self._db.transaction() as connection:
            connection.execute(
                "INSERT INTO batches (id, kind, root_name, root_path, dry_run, status, created_at, root_identity)"
                " VALUES (?, ?, ?, ?, ?, 'running', ?, ?)",
                (batch_id, kind, root.name or str(root), str(root), int(dry_run), time.time(), root_identity),
            )
            connection.executemany(
                "INSERT INTO planned_moves (batch_id, source_path, destination_path, size_bytes, modified_ns, file_id)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (batch_id, m.source_path, m.destination_path, m.size_bytes, m.modified_ns, m.file_id)
                    for m in planned
                ],
            )
        return batch_id

    def list_planned(self, batch_id: str) -> list[PlannedMove]:
        """Approved moves of ``batch_id`` that were never started, in their original order."""
        rows = self._db.query("SELECT * FROM planned_moves WHERE batch_id = ? ORDER BY id", (batch_id,))
        return [
            PlannedMove(
                source_path=row["source_path"],
                destination_path=row["destination_path"],
                size_bytes=row["size_bytes"],
                modified_ns=row["modified_ns"],
                file_id=row["file_id"],
                id=row["id"],
            )
            for row in rows
        ]

    def discard_planned(self, batch_id: str) -> int:
        """Forget moves that were never started (the batch is being reversed instead)."""
        with self._db.transaction() as connection:
            return connection.execute("DELETE FROM planned_moves WHERE batch_id = ?", (batch_id,)).rowcount

    def finish_batch(self, batch_id: str, status: str, note: str | None = None) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "UPDATE batches SET status = ?, note = ?, finished_at = ? WHERE id = ?",
                (status, note, time.time(), batch_id),
            )

    def get_batch(self, batch_id: str) -> BatchRecord | None:
        rows = self._db.query(_BATCH_SELECT + " WHERE b.id = ?", (batch_id,))
        return _batch_from_row(rows[0]) if rows else None

    def count_batches(self) -> int:
        rows = self._db.query("SELECT COUNT(*) AS n FROM batches")
        return int(rows[0]["n"])

    def list_batches(self, limit: int | None = 200) -> list[BatchRecord]:
        if limit is None:
            rows = self._db.query(_BATCH_SELECT + " ORDER BY b.created_at DESC")
        else:
            rows = self._db.query(_BATCH_SELECT + " ORDER BY b.created_at DESC LIMIT ?", (limit,))
        return [_batch_from_row(row) for row in rows]

    def list_recovery_batches(self, limit: int | None = None) -> list[BatchRecord]:
        query = (
            f"{_BATCH_SELECT} WHERE {_NEEDS_RECOVERY}"
            " OR status IN ('running', 'interrupted', 'partial', 'cancelled', 'undo_partial')"
            " ORDER BY b.created_at DESC"
        )
        rows = self._db.query(query) if limit is None else self._db.query(f"{query} LIMIT ?", (limit,))
        return [_batch_from_row(row) for row in rows]

    # ----- operations ----------------------------------------------------

    def record_operation(
        self,
        batch_id: str,
        op_type: str,
        *,
        source: str | None,
        destination: str | None,
        size: int | None = None,
        modified_ns: int | None = None,
        file_id: str | None = None,
        status: str = STATUS_PENDING,
        error: str | None = None,
        content_hash: str | None = None,
        planned_id: int | None = None,
    ) -> int:
        """Journal one operation. ``planned_id`` takes it off the waiting list in the same transaction."""
        with self._db.transaction() as connection:
            cursor = connection.execute(
                "INSERT INTO operations (batch_id, op_type, source_path, destination_path, size_bytes,"
                " modified_ns, file_id, status, error, created_at, content_hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    batch_id,
                    op_type,
                    source,
                    destination,
                    size,
                    modified_ns,
                    file_id,
                    status,
                    error,
                    time.time(),
                    content_hash,
                ),
            )
            if planned_id is not None:
                connection.execute("DELETE FROM planned_moves WHERE id = ?", (planned_id,))
            return int(cursor.lastrowid or 0)

    def update_operation(
        self,
        operation_id: int,
        status: str,
        *,
        destination: str | None = None,
        error: str | None = None,
        content_hash: str | None = None,
        moved_file_id: str | None = None,
        requeue: bool = False,
    ) -> None:
        """Record an outcome. ``requeue`` also puts the untouched file back on the waiting list."""
        with self._db.transaction() as connection:
            cursor = connection.execute(
                "UPDATE operations SET status = ?, error = ?, destination_path = COALESCE(?, destination_path),"
                " content_hash = COALESCE(?, content_hash), moved_file_id = COALESCE(?, moved_file_id) WHERE id = ?",
                (status, error, destination, content_hash, moved_file_id, operation_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("The move's history record is missing")
            if requeue:
                connection.execute(
                    "INSERT INTO planned_moves"
                    " (batch_id, source_path, destination_path, size_bytes, modified_ns, file_id)"
                    " SELECT batch_id, source_path, destination_path, size_bytes, modified_ns, file_id"
                    " FROM operations WHERE id = ?",
                    (operation_id,),
                )

    def set_content_result(self, operation_id: int, verified: bool, error: str | None = None) -> None:
        """Record whether the moved file still matched the SHA-256 taken before the move."""
        with self._db.transaction() as connection:
            connection.execute(
                "UPDATE operations SET content_verified = ?, error = COALESCE(?, error) WHERE id = ?",
                (int(verified), error, operation_id),
            )

    def recorded_by_another_operation(self, operation: OperationRecord) -> bool:
        """True when a different, still-standing move already accounts for this file's new location."""
        rows = self._db.query(
            "SELECT 1 FROM operations WHERE id <> ? AND op_type = ? AND status = ? AND destination_path = ?"
            " AND file_id IS ? AND (undo_status IS NULL OR undo_status <> ?) LIMIT 1",
            (operation.id, OP_MOVE, STATUS_SUCCESS, operation.destination_path, operation.file_id, UNDO_DONE),
        )
        return bool(rows)

    def set_undo_result(self, operation_id: int, undo_status: str, error: str | None = None) -> None:
        with self._db.transaction() as connection:
            cursor = connection.execute(
                "UPDATE operations SET undo_status = ?, undo_error = ?, undone_at = ? WHERE id = ?",
                (undo_status, error, time.time(), operation_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("The undo's history record is missing")

    def list_operations(self, batch_id: str) -> list[OperationRecord]:
        rows = self._db.query(
            "SELECT * FROM operations WHERE batch_id = ? ORDER BY id",
            (batch_id,),
        )
        return [_operation_from_row(row) for row in rows]

    def recover_interrupted(self) -> int:
        """Mark work left pending by a crash as interrupted; return how many rows changed."""
        with self._db.transaction() as connection:
            connection.execute(
                "UPDATE batches SET status = 'interrupted', finished_at = ?,"
                " note = 'One or more operations need recovery guidance' WHERE status = 'running'"
                " OR (status NOT IN ('interrupted', 'undo_partial') AND id IN"
                " (SELECT batch_id FROM operations WHERE status IN (?, ?)))",
                (time.time(), STATUS_PENDING, STATUS_INTERRUPTED),
            )
            connection.execute(
                "UPDATE batches SET status = 'undo_partial', finished_at = ?,"
                " note = 'One or more restores need recovery guidance'"
                " WHERE status <> 'undo_partial' AND id IN (SELECT batch_id FROM operations WHERE undo_status = ?)",
                (time.time(), UNDO_PENDING),
            )
            # Undo always closes its batch, so a leftover status means it stopped between two files.
            connection.execute(
                "UPDATE batches SET status = 'undo_partial', finished_at = ?,"
                " note = 'The undo did not finish; resume it to restore the remaining files'"
                " WHERE status NOT IN ('undone', 'undo_partial')"
                " AND id IN (SELECT batch_id FROM operations WHERE undo_status IS NOT NULL)",
                (time.time(),),
            )
            cursor = connection.execute(
                "UPDATE operations SET status = ?, error = 'The outcome was not recorded;"
                " verify the file locations in Recovery guidance.' WHERE status = ?",
                (STATUS_INTERRUPTED, STATUS_PENDING),
            )
            return cursor.rowcount

    def set_batch_status(self, batch_id: str, status: str, note: str | None = None) -> None:
        self.finish_batch(batch_id, status, note)

    # ----- scans and statistics ------------------------------------------

    def record_scan(
        self,
        *,
        root: Path,
        file_count: int,
        folder_count: int,
        total_bytes: int,
        category_counts: dict[str, int],
        issue_count: int,
    ) -> None:
        with self._db.transaction() as connection:
            connection.execute(
                "INSERT INTO scans (root_name, file_count, folder_count, total_bytes, category_counts,"
                " issue_count, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    root.name or str(root),
                    file_count,
                    folder_count,
                    total_bytes,
                    json.dumps(category_counts, sort_keys=True),
                    issue_count,
                    time.time(),
                ),
            )

    def recent_scans(self, limit: int = 20) -> list[ScanRecord]:
        rows = self._db.query("SELECT * FROM scans ORDER BY created_at DESC LIMIT ?", (limit,))
        return [
            ScanRecord(
                id=row["id"],
                root_name=row["root_name"],
                file_count=row["file_count"],
                folder_count=row["folder_count"],
                total_bytes=row["total_bytes"],
                category_counts=json.loads(row["category_counts"]),
                issue_count=row["issue_count"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def operation_totals(self) -> dict[str, int]:
        """Count operations (excluding dry runs) by status, across all batches."""
        totals = {STATUS_SUCCESS: 0, STATUS_FAILED: 0, STATUS_SKIPPED: 0, STATUS_INTERRUPTED: 0, STATUS_PENDING: 0}
        rows = self._db.query(
            "SELECT o.status AS status, COUNT(*) AS n FROM operations o"
            " JOIN batches b ON b.id = o.batch_id WHERE b.dry_run = 0 AND o.op_type = ? GROUP BY o.status",
            (OP_MOVE,),
        )
        for row in rows:
            totals[row["status"]] = row["n"]
        return totals

    def bytes_moved(self) -> int:
        """Total size of files successfully moved and not yet undone."""
        rows = self._db.query(
            "SELECT COALESCE(SUM(size_bytes), 0) AS total FROM operations"
            " WHERE op_type = ? AND status = ? AND (undo_status IS NULL OR undo_status != ?)",
            (OP_MOVE, STATUS_SUCCESS, UNDO_DONE),
        )
        return int(rows[0]["total"])

    def clear(self) -> None:
        """Delete history records only. User files are never touched.

        Refused while any file operation is active: clearing a pending move's
        record would let it finish with no history and no way to undo it.
        """
        with history_clear_lock(), self._db.transaction() as connection:
            connection.execute("DELETE FROM planned_moves")
            connection.execute("DELETE FROM operations")
            connection.execute("DELETE FROM batches")
            connection.execute("DELETE FROM scans")

    def close_thread_connection(self) -> None:
        """Release history resources owned by the calling worker."""
        self._db.close_thread_connection()


_NEEDS_RECOVERY = (
    "EXISTS (SELECT 1 FROM operations o WHERE o.batch_id = b.id AND o.op_type = 'move'"
    " AND (o.status IN ('pending', 'interrupted', 'failed') OR o.undo_status IN ('undoing', 'failed')))"
)
_BATCH_SELECT = (
    "SELECT b.*, (SELECT COUNT(*) FROM operations o WHERE o.batch_id = b.id) AS operation_count,"
    " (SELECT COUNT(*) FROM planned_moves p WHERE p.batch_id = b.id) AS planned_count,"
    f" {_NEEDS_RECOVERY} AS needs_recovery FROM batches b"
)


def _batch_from_row(row: sqlite3.Row) -> BatchRecord:
    return BatchRecord(
        id=row["id"],
        kind=row["kind"],
        root_name=row["root_name"],
        root_path=row["root_path"],
        dry_run=bool(row["dry_run"]),
        status=row["status"],
        created_at=row["created_at"],
        finished_at=row["finished_at"],
        note=row["note"],
        operation_count=row["operation_count"],
        root_identity=row["root_identity"],
        needs_recovery=bool(row["needs_recovery"]),
        planned_count=row["planned_count"],
    )


def _operation_from_row(row: sqlite3.Row) -> OperationRecord:
    return OperationRecord(
        id=row["id"],
        batch_id=row["batch_id"],
        op_type=row["op_type"],
        source_path=row["source_path"],
        destination_path=row["destination_path"],
        size_bytes=row["size_bytes"],
        modified_ns=row["modified_ns"],
        file_id=row["file_id"],
        status=row["status"],
        error=row["error"],
        created_at=row["created_at"],
        undo_status=row["undo_status"],
        undo_error=row["undo_error"],
        undone_at=row["undone_at"],
        content_hash=row["content_hash"],
        content_verified=None if row["content_verified"] is None else bool(row["content_verified"]),
        moved_file_id=row["moved_file_id"],
    )
