"""History: recorded batches, their operations, and guarded undo."""

from __future__ import annotations

import customtkinter as ctk

from smart_file_organizer.core.export import history_export
from smart_file_organizer.core.models import (
    OP_CREATE_FOLDER,
    OP_MOVE,
    BatchRecord,
    OperationRecord,
    PlannedMove,
)
from smart_file_organizer.core.recovery import (
    UNFINISHED_BATCH_STATUSES,
    RecoveryError,
    recovery_steps,
    unfinished_batches,
)
from smart_file_organizer.core.resume import (
    DIRECTION_UNDO,
    RESUME_CLOSE,
    RESUME_MANUAL,
    RESUME_MOVE,
    RESUME_RECORD,
    ResumeError,
    ResumePreview,
    ResumeResult,
    preview_resume,
    resume_batch,
)
from smart_file_organizer.core.undo import (
    UndoError,
    UndoPreview,
    preview_undo,
    undo_batch,
)
from smart_file_organizer.ui import theme
from smart_file_organizer.ui.components import dialogs
from smart_file_organizer.ui.components.tasks import TaskContext
from smart_file_organizer.ui.components.widgets import Banner, Card, Column, FileTable
from smart_file_organizer.ui.pages.base import BasePage, button, muted_label
from smart_file_organizer.utils.formatting import format_size, format_timestamp

UNDO_KEY = "undo"  # Undo and Resume share it: only one of them may run at a time.


class HistoryPage(BasePage):
    title = "History"
    description = (
        "Review the paths and outcomes recorded for each batch. Undo checks the remaining recorded moves before "
        "restoring them. Resume finishes a batch that was cancelled, failed or interrupted by a crash."
    )

    def build(self, body: ctk.CTkFrame) -> None:
        body.grid_rowconfigure(1, weight=1)
        body.grid_rowconfigure(3, weight=1)
        toolbar = ctk.CTkFrame(body, fg_color="transparent")
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        button(toolbar, "Undo batch…", self._undo, primary=True, width=120).pack(side="left")
        button(toolbar, "Resume batch…", self._resume, width=130).pack(side="left", padx=8)
        button(toolbar, "Recovery guidance…", self._recovery, width=160).pack(side="left")
        button(toolbar, "Refresh", self.refresh, width=90).pack(side="left", padx=8)
        button(toolbar, "Export history…", self._export, width=130).pack(side="left")
        button(toolbar, "Clear history…", self._clear, width=130).pack(side="left", padx=8)
        self._note = muted_label(toolbar, "")
        self._note.pack(side="right")

        self._banner = Banner(body)
        self._banner.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        batches = Card(body)
        batches.grid(row=2, column=0, sticky="nsew", pady=(0, 10))
        batches.grid_columnconfigure(0, weight=1)
        batches.grid_rowconfigure(0, weight=1)
        self._batches = FileTable(
            batches,
            [
                Column("when", "Started", 140),
                Column("kind", "Kind", 90),
                Column("folder", "Folder", 200),
                Column("status", "Status", 120),
                Column("ops", "Operations", 90, "e"),
                Column("note", "Summary", 360),
            ],
            on_select=self._load_operations,
            height=7,
            selectmode="browse",
        )
        self._batches.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)

        details = Card(body)
        details.grid(row=3, column=0, sticky="nsew")
        details.grid_columnconfigure(0, weight=1)
        details.grid_rowconfigure(0, weight=1)
        self._operations = FileTable(
            details,
            [
                Column("when", "Time", 130),
                Column("op", "Operation", 90),
                Column("source", "Original location", 340),
                Column("destination", "Current / new location", 340),
                Column("size", "Size", 80, "e"),
                Column("status", "Status", 100),
                Column("content", "Content", 100),
                Column("undo", "Undo", 110),
                Column("error", "Error / reason", 260),
            ],
            height=8,
            selectmode="browse",
        )
        self._operations.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
        self._operations.set_tag_style("bad", theme.DANGER)

    def refresh(self) -> None:
        self._batches.clear()
        self._operations.clear()
        history = self.ctx.history
        recent = history.list_batches()
        recent_ids = {batch.id for batch in recent}
        # Keep older unresolved work accessible even after the recent page fills up.
        older = [batch for batch in unfinished_batches(history) if batch.id not in recent_ids and batch.needs_recovery]
        for batch in (*recent, *older):
            self._batches.insert(
                [
                    format_timestamp(batch.created_at),
                    "Preview" if batch.dry_run else batch.kind.title(),
                    batch.root_name,
                    "Needs recovery" if batch.needs_recovery else batch.status.replace("_", " ").title(),
                    str(batch.operation_count),
                    batch.note or "",
                ],
                batch,
            )
        self._note.configure(text=f"{len(recent) + len(older):,} of {history.count_batches():,} batches shown")

    def _selected_batch(self) -> BatchRecord | None:
        batch = self._batches.selected_payload()
        if batch is None:
            dialogs.info(self, "Select a batch", "Select a batch in the list first.")
        return batch

    def _load_operations(self) -> None:
        batch = self._batches.selected_payload()
        self._operations.clear()
        self._banner.hide()
        if batch is None:
            return
        current_batch = self.ctx.history.get_batch(batch.id)
        if current_batch is None:
            return
        for operation in self.ctx.history.list_operations(batch.id):
            self._operations.insert(
                _operation_row(operation),
                operation,
                tags=("bad",)
                if operation.status in ("failed", "interrupted") or operation.content_verified is False
                else (),
            )
        for planned in self.ctx.history.list_planned(batch.id):
            self._operations.insert(_planned_row(planned))
        if current_batch.needs_recovery or current_batch.status in UNFINISHED_BATCH_STATUSES:
            # An unfinished batch is exactly when the user needs to know what to do next.
            self._recovery(silent_when_clean=True)

    def _undo(self) -> None:
        batch = self._selected_batch()
        if batch is None:
            return
        try:
            preview = preview_undo(batch.id, self.ctx.history)
        except UndoError as exc:
            dialogs.error(self, "Cannot undo", str(exc))
            return
        if not preview.can_undo:
            self._show_blocked(preview)
            return
        extra = (
            " Empty folders will be removed only if their recorded identities still match."
            if any(op.op_type == OP_CREATE_FOLDER for op in self.ctx.history.list_operations(batch.id))
            else ""
        )
        warning = (
            "\n\nThis batch also needs Recovery guidance. Undo does not reverse an unrecorded move."
            if preview.batch.needs_recovery
            else ""
        )
        if preview.batch.planned_count:
            warning += f"\n\n{preview.batch.planned_count:,} approved move(s) that never started will be dropped."
        if not dialogs.confirm(
            self,
            "Undo batch",
            f"Move {len(preview.items)} file(s) back to their original locations?{extra}\n\n"
            "Undo checks all recorded files before starting. If something changes during Undo, it may finish partly."
            f"{warning}",
        ):
            return

        def work(task: TaskContext):
            return undo_batch(batch.id, self.ctx.history, cancel_event=task.cancel_event)

        def success(result) -> None:
            self.notify(f"Undo finished: {result.restored} restored, {result.failed} failed, {result.skipped} skipped.")
            if result.messages:
                self._banner.show("\n".join(result.messages[:6]), color=theme.WARNING)
            else:
                self._banner.hide()
            self.refresh()

        self.runner.submit(UNDO_KEY, work, on_success=success, on_error=lambda m: dialogs.error(self, "Undo failed", m))

    def _resume(self) -> None:
        batch = self._selected_batch()
        if batch is None:
            return
        try:
            preview = preview_resume(batch.id, self.ctx.history)
        except ResumeError as exc:
            dialogs.error(self, "Cannot resume", str(exc))
            return
        if not preview.items and not preview.closes_undo:
            self._banner.show("Every file in this batch is accounted for. Nothing to resume.", color=theme.SUCCESS)
            return
        if not preview.can_resume:
            self._recovery(silent_when_clean=True)
            return
        verify = self.ctx.settings.verify_content
        if not dialogs.confirm(self, "Resume batch", _resume_question(preview)):
            return

        def work(task: TaskContext) -> ResumeResult:
            return resume_batch(
                batch.id,
                self.ctx.history,
                verify_content=verify,
                cancel_event=task.cancel_event,
                progress=lambda done, total: task.report(f"Resuming {done:,} of {total:,}…"),
            )

        def success(result: ResumeResult) -> None:
            verb = "restored" if result.direction == DIRECTION_UNDO else "moved"
            headline = (
                f"Resume {'finished' if result.finished else 'stopped early'}: {result.moved} {verb}, "
                f"{result.recorded} recorded, {result.skipped} skipped, {result.failed} failed, "
                f"{result.manual} left for you to check."
            )
            self.refresh()
            self.notify(headline)
            if result.messages or not result.finished:
                self._banner.show("\n".join((headline, *result.messages[:6])), color=theme.WARNING)
            else:
                self._banner.hide()

        self.runner.submit(
            UNDO_KEY,
            work,
            on_success=success,
            on_error=lambda m: dialogs.error(self, "Resume failed", m),
            on_progress=self.notify,
        )

    def _show_blocked(self, preview: UndoPreview) -> None:
        reasons = [f"• {item.current.name}: {item.reason}" for item in preview.blocked[:10]]
        more = len(preview.blocked) - len(reasons)
        if more > 0:
            reasons.append(f"…and {more} more.")
        message = "\n".join(reasons) or " ".join(preview.notes) or "Nothing is left to undo."
        if not preview.blocked:
            self._banner.show(message, color=theme.WARNING)
            return
        self._banner.show(
            f"Undo refused: {len(preview.blocked)} file(s) cannot be restored safely. "
            f"No files were changed.\n{message}",
            color=theme.DANGER,
        )

    def _recovery(self, *, silent_when_clean: bool = False) -> None:
        batch = self._selected_batch() if not silent_when_clean else self._batches.selected_payload()
        if batch is None:
            return
        try:
            steps = recovery_steps(batch.id, self.ctx.history)
        except RecoveryError as exc:
            dialogs.error(self, "No guidance", str(exc))
            return
        current = self.ctx.history.get_batch(batch.id)
        waiting = current.planned_count if current is not None else 0
        if waiting:
            note = f"{waiting:,} approved move(s) never started. Use Resume batch… to finish them."
        if not steps and waiting:
            self._banner.show(note, color=theme.WARNING)
            return
        if not steps:
            if not silent_when_clean:
                self._banner.show(
                    "Every move in this batch finished cleanly. Nothing needs attention.", color=theme.SUCCESS
                )
            return
        lines = "\n".join(f"• {step.text}" for step in steps[:8])
        extra = len(steps) - 8
        if extra > 0:
            lines += f"\n…and {extra} more."
        if waiting:
            lines += f"\n{note}"
        self._banner.show(f"{len(steps)} move(s) need a decision:\n{lines}", color=theme.WARNING)

    def _export(self) -> None:
        if not self.ctx.history.list_batches(limit=1):
            dialogs.info(self, "Nothing to export", "History is empty.")
            return
        written = dialogs.save_report(self, "Export history", "history.csv", lambda: history_export(self.ctx.history))
        if written is not None:
            self.notify(f"History exported to {written}")

    def _clear(self) -> None:
        if not dialogs.confirm(
            self,
            "Clear history",
            "This deletes the history records only. Files on disk are not touched, but you will no longer be able "
            "to undo past batches.",
        ):
            return
        if self.runner.any_busy():
            dialogs.info(
                self, "Operation in progress", "Wait for the running operation to finish before clearing history."
            )
            return
        try:
            self.ctx.history.clear()
        except RuntimeError as exc:
            dialogs.error(self, "Cannot clear history yet", str(exc))
            return
        self.refresh()
        self.notify("History cleared. Your files were not changed.")


def _resume_question(preview: ResumePreview) -> str:
    counts = {action: len(preview.with_action(action)) for action in (RESUME_MOVE, RESUME_RECORD, RESUME_CLOSE)}
    undoing = preview.direction == DIRECTION_UNDO
    lines = [
        "This batch was being undone, so resuming finishes the undo."
        if undoing
        else f"Finish this batch in\n{preview.batch.root_path}?",
        "",
    ]
    if counts[RESUME_MOVE]:
        lines.append(f"• {counts[RESUME_MOVE]:,} file(s) will be {'restored' if undoing else 'moved as approved'}.")
    if counts[RESUME_RECORD]:
        lines.append(f"• {counts[RESUME_RECORD]:,} file(s) already moved; only their history record is completed.")
    if counts[RESUME_CLOSE]:
        lines.append(f"• {counts[RESUME_CLOSE]:,} file(s) no longer qualify and will be skipped with a reason.")
    if manual := len(preview.with_action(RESUME_MANUAL)):
        lines.append(f"• {manual:,} file(s) are uncertain and will be left alone. See Recovery guidance.")
    if preview.closes_undo:
        lines.append("• Every file is already back; the undo record is completed.")
    return "\n".join((*lines, "", "Every file is checked again before it is moved. Nothing is overwritten."))


def _content_text(operation: OperationRecord) -> str:
    if operation.op_type != OP_MOVE or operation.content_hash is None:
        return "-"
    return {True: "Verified", False: "Changed", None: "Not checked"}[operation.content_verified]


def _planned_row(planned: PlannedMove) -> list[str]:
    size = format_size(planned.size_bytes) if planned.size_bytes is not None else "-"
    return ["-", "move", planned.source_path, planned.destination_path, size, "Not started", "-", "-", ""]


def _operation_row(operation: OperationRecord) -> list[str]:
    undo = operation.undo_status or ("-" if operation.op_type == OP_CREATE_FOLDER else "not undone")
    return [
        format_timestamp(operation.created_at),
        operation.op_type.replace("_", " "),
        operation.source_path or "-",
        operation.destination_path or "-",
        format_size(operation.size_bytes) if operation.size_bytes is not None else "-",
        operation.status.title(),
        _content_text(operation),
        undo.replace("_", " ").title(),
        operation.error or operation.undo_error or "",
    ]
