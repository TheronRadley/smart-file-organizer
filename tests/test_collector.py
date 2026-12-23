"""Discarded window objects must never be finalized by a worker thread."""

from __future__ import annotations

import gc
import threading
from collections.abc import Callable, Iterator

import pytest

from smart_file_organizer.ui.components.tasks import MainThreadCollector


class FakeWidget:
    """Collects ``after`` callbacks so a test can play the Tk loop."""

    def __init__(self) -> None:
        self.scheduled: list[Callable[[], None]] = []

    def after(self, _delay: int, callback: Callable[[], None]) -> None:
        self.scheduled.append(callback)

    def tick(self) -> None:
        self.scheduled.pop(0)()


class Discarded:
    """Stands in for a font: only the collector can free it, and its finalizer notes the thread."""

    def __init__(self, finalized_on: list[int]) -> None:
        self.cycle = self
        self._finalized_on = finalized_on

    def __del__(self) -> None:
        self._finalized_on.append(threading.get_ident())


@pytest.fixture(autouse=True)
def collector_restored() -> Iterator[None]:
    gc.collect()
    yield
    gc.enable()


def _allocate_on_a_worker() -> list[list[int]]:
    """Create enough objects to trigger a collection, and keep them so that one stays due."""
    kept: list[list[int]] = []
    thread = threading.Thread(target=lambda: kept.extend([] for _ in range(200_000)))
    thread.start()
    thread.join()
    return kept


def test_python_would_finalize_on_the_worker() -> None:
    finalized_on: list[int] = []
    Discarded(finalized_on)
    _allocate_on_a_worker()
    assert finalized_on and finalized_on[0] != threading.get_ident()


def test_finalizers_run_on_the_window_thread_only() -> None:
    finalized_on: list[int] = []
    widget = FakeWidget()
    collector = MainThreadCollector(widget)
    Discarded(finalized_on)
    kept = _allocate_on_a_worker()
    assert kept and finalized_on == []
    widget.tick()
    assert finalized_on == [threading.get_ident()]
    assert len(widget.scheduled) == 1, "the next collection must be scheduled"
    collector.stop()
    assert gc.isenabled()
