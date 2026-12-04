"""Unit of Work protocol for atomic multi-step persistence."""

from __future__ import annotations

from typing import Protocol


class UnitOfWork(Protocol):
    """Context manager protocol representing an atomic transaction boundary."""

    def __enter__(self) -> UnitOfWork: ...

    def __exit__(self, exc_type, exc_val, exc_tb) -> None: ...
