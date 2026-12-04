"""Django transaction Unit of Work implementation."""

from __future__ import annotations

from django.db import transaction


class DjangoUnitOfWork:
    """Wraps Django's transaction.atomic() for use-case orchestration."""

    def __init__(self) -> None:
        self._atomic = None

    def __enter__(self) -> DjangoUnitOfWork:
        self._atomic = transaction.atomic()
        self._atomic.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._atomic is not None:
            self._atomic.__exit__(exc_type, exc_val, exc_tb)
