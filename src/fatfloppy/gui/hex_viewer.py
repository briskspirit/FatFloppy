"""Read-only hex preview with a bounded cost when a disk file is opened."""

from PyQt6.QtCore import QAbstractListModel, Qt, QTimer
from PyQt6.QtGui import QAction, QKeySequence
from PyQt6.QtWidgets import QApplication, QPlainTextEdit, QStackedWidget, QTableView

BYTES_PER_LINE = 16
# Keep character-level text selection on small files. Beyond 2,048 lines,
# use a fixed-height table so Qt never needs to lay out an entire hex document.
TEXT_LIMIT = 2048 * BYTES_PER_LINE
_PRINTABLE = bytes(i if 32 <= i < 127 else ord(".") for i in range(256))


def format_hex_line(content: bytes, offset: int) -> str:
    chunk = content[offset : offset + BYTES_PER_LINE]
    left = chunk[:8].hex(" ").upper()
    right = chunk[8:].hex(" ").upper()
    text = chunk.translate(_PRINTABLE).decode("ascii")
    return f"{offset:08X}  {left:23}  {right:23}  {text:16}"


def format_hex_dump(content: bytes) -> str:
    return "\n".join(
        format_hex_line(content, i) for i in range(0, len(content), BYTES_PER_LINE)
    )


class _HexRows(QAbstractListModel):
    """Each row derives its address, hex and ASCII from the original bytes."""

    def __init__(self, parent):
        super().__init__(parent)
        self.content = b""

    def set_bytes(self, content: bytes) -> None:
        self.beginResetModel()
        self.content = content
        self.endResetModel()

    def rowCount(self, parent=None) -> int:  # noqa: N802
        if parent is not None and parent.isValid():
            return 0
        return (len(self.content) + BYTES_PER_LINE - 1) // BYTES_PER_LINE

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and index.isValid():
            return format_hex_line(self.content, index.row() * BYTES_PER_LINE)
        return None


class HexViewer(QStackedWidget):
    """Retain bytes when the tab is hidden and render only on demand."""

    def __init__(self, dock):
        super().__init__(dock)
        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.addWidget(self._text)

        self._table = QTableView()
        self._table.setShowGrid(False)
        self._table.setWordWrap(False)
        self._table.verticalHeader().hide()
        self._table.horizontalHeader().hide()
        self._table.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self._table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self._table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self._rows = _HexRows(self._table)
        self._table.setModel(self._rows)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        copy = QAction("Copy", self._table)
        copy.setShortcuts(QKeySequence.StandardKey.Copy)
        copy.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        copy.triggered.connect(self._copy_rows)
        self._table.addAction(copy)
        self._table.addAction("Select All", self._table.selectAll)
        self.addWidget(self._table)

        self._content = b""
        self._pending = False
        self._active = False
        # Selecting a text file can hide a previously active hex tab in the
        # same event. Wait for that switch before doing any layout work.
        self._render = QTimer(self)
        self._render.setSingleShot(True)
        self._render.timeout.connect(self._show_pending)
        dock.visibilityChanged.connect(self._set_active)

    def _set_active(self, visible: bool) -> None:
        self._active = visible
        if visible and self._pending:
            self._render.start(0)

    def set_bytes(self, data: bytes) -> None:
        self.clear()
        self._content = bytes(data)
        self._pending = bool(data)
        if self._active and self._pending:
            self._render.start(0)

    def clear(self) -> None:
        self._render.stop()
        self._pending = False
        self._content = b""
        self._text.clear()
        if self._rows.content:
            self._rows.set_bytes(b"")

    def _show_pending(self) -> None:
        if not self._active or not self._pending:
            return
        if len(self._content) <= TEXT_LIMIT:
            self._text.setPlainText(format_hex_dump(self._content))
            self.setCurrentWidget(self._text)
        else:
            self._rows.set_bytes(self._content)
            self.setCurrentWidget(self._table)
            metrics = self._table.fontMetrics()
            self._table.verticalHeader().setMinimumSectionSize(1)
            self._table.verticalHeader().setDefaultSectionSize(metrics.height() + 2)
            self._table.setColumnWidth(0, metrics.horizontalAdvance("W" * 76) + 12)
            self._table.scrollToTop()
            self._table.horizontalScrollBar().setValue(0)
        self._pending = False

    def _copy_rows(self) -> None:
        selected = sorted(
            self._table.selectionModel().selection(), key=lambda r: r.top()
        )
        if selected:
            QApplication.clipboard().setText(
                "\n".join(
                    format_hex_line(self._content, row * BYTES_PER_LINE)
                    for block in selected
                    for row in range(block.top(), block.bottom() + 1)
                )
            )

    def toPlainText(self) -> str:  # noqa: N802
        """Explicit callers may request the complete dump, even while hidden."""
        if not self._pending and self.currentWidget() is self._text:
            return self._text.toPlainText()
        return format_hex_dump(self._content)

    def isReadOnly(self) -> bool:  # noqa: N802
        return True
