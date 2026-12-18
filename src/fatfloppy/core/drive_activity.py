"""Per-operation feedback from the drive, independent of Qt and the filesystem."""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Optional

_reporter: ContextVar[Optional[Callable[[str, int, int], None]]] = ContextVar(
    "drive_activity", default=None
)


@contextmanager
def report_drive_activity(callback: Callable[[str, int, int], None]):
    """Scope a listener to this worker, including drivers created during open."""
    token = _reporter.set(callback)
    try:
        yield
    finally:
        _reporter.reset(token)


def drive_activity(message: str, completed: int = 0, total: int = 0) -> None:
    """Report a seek or drive phase without replacing a batch's overall progress."""
    report = _reporter.get()
    if report is not None:
        report(message, completed, total)
