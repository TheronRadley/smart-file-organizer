"""Read-only cancellation flags, including work owned by several callers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


# Describe the small set of instructions a cancellation flag must provide.
class Cancellation(Protocol):
    # A set flag means that the owner has asked the work to stop.
    def is_set(self) -> bool: ...


# Store several stop flags together without allowing the group to be changed.
@dataclass(frozen=True)
class AnyCancellation:
    # Each flag can be controlled by a different caller.
    flags: tuple[Cancellation, ...]

    def is_set(self) -> bool:
        # Stop as soon as any one of the owners asks to stop.
        return any(flag.is_set() for flag in self.flags)
