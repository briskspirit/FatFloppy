# src/fatfloppy/gui/worker.py
"""
Worker thread for long-running disk operations.
"""

import inspect
from threading import Event
from typing import Callable

from PyQt6.QtCore import QThread, pyqtSignal

from ..core.drive_activity import report_drive_activity


class DiskOperationWorker(QThread):
    """
    Worker thread for executing long-running disk operations.

    Signals:
        progress: Emitted with (current, total, message) for progress updates
        finished: Inherited from QThread, emitted after run() returns.
    """

    progress = pyqtSignal(int, int, str)
    drive_activity = pyqtSignal(str, int, int)

    def __init__(self, operation: Callable, *args, **kwargs):
        """
        Initialize worker thread.

        Args:
            operation: The function to execute in the thread
            *args: Positional arguments for the operation
            **kwargs: Keyword arguments for the operation
        """
        super().__init__()
        self.operation = operation
        self.args = args
        self.kwargs = kwargs
        self._cancelled = Event()
        self.result = None
        self.error = None

    def cancel(self) -> None:
        """Request cancellation of the operation."""
        self._cancelled.set()

    def run(self) -> None:
        """Supply progress and cancellation callbacks to operations that request them."""
        try:

            def progress_callback(current: int, total: int, message: str = ""):
                if not self._cancelled.is_set():
                    self.progress.emit(current, total, message)

            sig = inspect.signature(self.operation)
            call = sig.bind_partial(*self.args, **self.kwargs)
            for name, callback in (
                ("progress_callback", progress_callback),
                ("is_cancelled", self._cancelled.is_set),
            ):
                parameter = sig.parameters.get(name)
                if parameter and parameter.kind not in (
                    inspect.Parameter.VAR_POSITIONAL,
                    inspect.Parameter.VAR_KEYWORD,
                ):
                    call.arguments.setdefault(name, callback)
            with report_drive_activity(
                self.drive_activity.emit, self._cancelled.is_set
            ):
                self.result = self.operation(*call.args, **call.kwargs)
        except Exception as exc:
            self.error = exc
