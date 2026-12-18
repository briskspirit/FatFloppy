# src/fatfloppy/gui/progress_dialog.py
"""
Progress dialog for long-running operations.
"""

from typing import Optional

from PyQt6.QtCore import QElapsedTimer, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

DIALOG_MIN_WIDTH = 400
PROGRESS_MAX = 100
DETAIL_LABEL_FONT_SIZE = "9pt"


class ProgressDialog(QDialog):
    """Modal progress dialog with optional cancellation."""

    cancellation_requested = pyqtSignal()

    def __init__(
        self,
        title: str = "Operation in Progress",
        message: str = "Please wait...",
        cancelable: bool = False,
        parent: Optional[QWidget] = None,
    ):
        """
        Initialize progress dialog.

        Args:
            title: Dialog window title
            message: Initial message to display
            cancelable: Whether to show a cancel button
            parent: Parent widget
        """
        super().__init__(parent)
        self.setWindowTitle(title)

        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.WindowModal)

        self.setMinimumWidth(DIALOG_MIN_WIDTH)

        if not cancelable:
            self.setWindowFlags(
                Qt.WindowType.Dialog
                | Qt.WindowType.CustomizeWindowHint
                | Qt.WindowType.WindowTitleHint
                | Qt.WindowType.WindowStaysOnTopHint
            )
        else:
            self.setWindowFlags(
                Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint
            )

        self._cancelled = False
        self._overall = (0, 0)
        self._drive = (0, 0)

        layout = QVBoxLayout()

        self.message_label = QLabel(message)
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)

        self.progress_bar = QProgressBar()
        # A USB command may take seconds before we know the amount of work.
        self.progress_bar.setRange(0, 0)
        layout.addWidget(self.progress_bar)

        self.detail_label = QLabel("")
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet(
            f"QLabel {{ color: gray; font-size: {DETAIL_LABEL_FONT_SIZE}; }}"
        )
        self.detail_label.hide()
        layout.addWidget(self.detail_label)

        self.drive_label = QLabel()
        self.drive_label.setTextFormat(Qt.TextFormat.PlainText)
        self.drive_label.setWordWrap(True)
        self.drive_label.hide()
        layout.addWidget(self.drive_label)
        self._started = QElapsedTimer()
        self._started.start()
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._show_activity)

        if cancelable:
            self.cancel_button = QPushButton("Cancel")
            self.cancel_button.clicked.connect(self._on_cancel)
            layout.addWidget(self.cancel_button)
        else:
            self.cancel_button = None

        self.setLayout(layout)

    def update_drive_activity(
        self, message: str, completed: int = 0, total: int = 0
    ) -> None:
        """Keep low-level drive activity separate from overall file progress."""
        self._drive = completed, total
        self._activity = message
        if not self._clock.isActive():
            self._clock.start(1000)
        self._show_activity()
        self.drive_label.show()
        self._update_bar()

    def _show_activity(self) -> None:
        minutes, seconds = divmod(self._started.elapsed() // 1000, 60)
        self.drive_label.setText(f"{self._activity}  ·  {minutes}:{seconds:02d}")

    def set_message(self, message: str) -> None:
        """
        Update the main message label.

        Args:
            message: The message to display.
        """
        self.message_label.setText(message)

    def update_progress(self, current: int, total: int, message: str = "") -> None:
        """
        Update progress bar and message.

        Args:
            current: Current progress value
            total: Total progress value (max)
            message: Optional detail message
        """
        self._overall = current, total
        self._update_bar()
        if message:
            self.detail_label.setText(message)
            self.detail_label.show()

    def _update_bar(self) -> None:
        # A "processing 1 file" counter has no useful intermediate values.
        # Give track counts priority then, but keep multi-file progress stable.
        current, total = self._overall
        if self._clock.isActive() and (total <= 0 or (current, total) == (0, 1)):
            current, total = self._drive
        if total > 0:
            self.progress_bar.setRange(0, PROGRESS_MAX)
            self.progress_bar.setValue(int(current / total * PROGRESS_MAX))
        else:
            self.progress_bar.setRange(0, 0)

    def reject(self) -> None:
        """Escape must not stop the event loop while a worker is still active."""
        if self.cancel_button:
            self._on_cancel()

    def closeEvent(self, event) -> None:  # noqa: N802
        event.ignore()
        self.reject()

    def was_cancelled(self) -> bool:
        """
        Check if operation was cancelled.

        Returns:
            True if the operation was cancelled, False otherwise.
        """
        return self._cancelled

    def _on_cancel(self) -> None:
        """Handle Cancel, Escape or close while waiting for the worker to finish."""
        if self._cancelled:
            return
        self._cancelled = True
        if self.cancel_button:
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText("Cancelling...")
        self.set_message("Cancelling operation...")
        self.cancellation_requested.emit()
