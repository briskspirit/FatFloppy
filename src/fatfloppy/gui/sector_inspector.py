"""A read-only, byte-addressed view separate from both file viewers."""

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPalette, QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QDockWidget,
    QLabel,
    QPlainTextEdit,
    QTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from fatfloppy.core.sectors import DecodedSector

ROW_BYTES = 8
HEX_WIDTH = ROW_BYTES * 3 - 1


def sector_dump(data: bytes) -> str:
    """Fit the offset, eight hex bytes and matching ASCII in a narrow dock."""
    lines = []
    for start in range(0, len(data), ROW_BYTES):
        row = data[start : start + ROW_BYTES]
        text = "".join(chr(value) if 32 <= value < 127 else "." for value in row)
        lines.append(f"{start:04X}  {row.hex(' ').upper():{HEX_WIDTH}}  {text}")
    return "\n".join(lines)


class _InspectorPane(QWidget):
    def minimumSizeHint(self):  # noqa: N802
        # A dock splitter only sees the single-line minimum of a wrapped
        # caption. Reserve its actual height before laying out the byte rows.
        size = super().minimumSizeHint()
        width = max(size.width(), self.width())
        size.setHeight(max(size.height(), self.layout().minimumHeightForWidth(width)))
        return size

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.updateGeometry()


class SectorInspector(QDockWidget):
    def __init__(self, parent):
        super().__init__("Sector Inspector", parent)
        self.setObjectName("SectorInspectorDock")
        pane = _InspectorPane()
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(6, 2, 6, 6)
        layout.setSpacing(4)
        self.tools = QToolBar()
        self.tools.setMovable(False)
        self.tools.setStyleSheet(
            "QToolBar { border: none; padding: 0; spacing: 1px; }"
            "QToolButton { padding: 5px 3px; }"
        )
        self.previous = self.tools.addAction("Previous")
        self.next = self.tools.addAction("Next")
        self.tools.addSeparator()
        self.copy = self.tools.addAction("Copy Hex")
        self.copy.triggered.connect(self.copy_hex)
        self.export = self.tools.addAction("Export…")
        self.owner = self.tools.addAction("Show File")
        layout.addWidget(self.tools)
        self.address = QLabel()
        self.health = QLabel()
        self.location = QLabel()
        for label in (self.address, self.location, self.health):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(label)
        self.dump = QPlainTextEdit()
        self.dump.setAccessibleName("Sector offset, hexadecimal bytes and ASCII")
        self.dump.setReadOnly(True)
        self.dump.selectionChanged.connect(self._clear_highlight)
        self.dump.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.dump, 1)
        self.setWidget(pane)
        self.sector: Optional[DecodedSector] = None
        self.clear()

    def set_dump_font(self, font):
        """Reserve six complete rows and both byte columns at the active font."""
        self.dump.setFont(font)
        metrics = self.dump.fontMetrics()
        margins = int(2 * self.dump.document().documentMargin()) + 2
        row = sector_dump(bytes(ROW_BYTES))
        self.dump.setMinimumSize(
            metrics.horizontalAdvance(row)
            + self.dump.verticalScrollBar().sizeHint().width()
            + margins,
            6 * metrics.lineSpacing() + margins,
        )

    def copy_hex(self):
        if self.sector and self.sector.data is not None:
            QApplication.clipboard().setText(self.sector.data.hex(" ").upper())

    def _clear_highlight(self) -> None:
        self.dump.setExtraSelections([])

    def highlight(self, offset: int, length: int) -> None:
        """Reveal a byte range in both columns without altering the dump."""
        data = self.sector.data if self.sector else None
        if not data or not 0 <= offset < len(data) or length <= 0:
            self._clear_highlight()
            return

        stop = min(offset + length, len(data))
        palette = self.dump.palette()
        selections = []
        for row in range(offset // ROW_BYTES, (stop - 1) // ROW_BYTES + 1):
            base = row * ROW_BYTES
            first = max(0, offset - base)
            end = min(ROW_BYTES, stop - base)
            block = self.dump.document().findBlockByNumber(row)
            hex_start = block.position() + len(f"{base:04X}  ")
            ascii_start = hex_start + HEX_WIDTH + 2
            for left, right in (
                (hex_start + 3 * first, hex_start + 3 * end - 1),
                (ascii_start + first, ascii_start + end),
            ):
                hit = QTextEdit.ExtraSelection()
                hit.cursor = QTextCursor(block)
                hit.cursor.setPosition(left)
                hit.cursor.setPosition(right, QTextCursor.MoveMode.KeepAnchor)
                hit.format.setBackground(palette.brush(QPalette.ColorRole.Highlight))
                hit.format.setForeground(
                    palette.brush(QPalette.ColorRole.HighlightedText)
                )
                selections.append(hit)

        # The range caption may have wrapped, reducing the viewport height.
        self.widget().layout().activate()
        # Keep the ordinary cursor unselected so Copy still acts on manual selections.
        cursor = self.dump.textCursor()
        cursor.setPosition(selections[0].cursor.selectionStart())
        self.dump.setTextCursor(cursor)
        self.dump.ensureCursorVisible()
        # Qt only reveals the cursor row. In this unwrapped view the scrollbar
        # counts rows, so we can expose the whole range or start a long one at
        # the top without moving the cursor away from the first matching byte.
        last = self.dump.cursorRect(selections[-1].cursor)
        if last.bottom() >= self.dump.viewport().height():
            self.dump.verticalScrollBar().setValue(cursor.blockNumber())
        self.dump.setExtraSelections(selections)

    def clear(self):
        self._clear_highlight()
        self.sector = None
        self.address.setText("Double-click a sector on the map to inspect it.")
        self.health.clear()
        self.location.clear()
        self.location.setToolTip("")
        self.location.hide()
        self.owner.setVisible(False)
        self.dump.clear()
        self.dump.setPlaceholderText("")
        self.export.setEnabled(False)
        self.copy.setEnabled(False)
        self.previous.setEnabled(False)
        self.next.setEnabled(False)

    def display(self, sector: DecodedSector, address: str, count: int):
        self._clear_highlight()
        self.sector = sector
        info = sector.info
        self.export.setEnabled(sector.data is not None)
        self.copy.setEnabled(sector.data is not None)
        self.previous.setEnabled(info.lba > 0)
        self.next.setEnabled(info.lba + 1 < count)
        self.address.setText(address)
        self.health.setText(" · ".join(filter(None, (info.status, info.detail))))
        if sector.data is None:
            self.dump.clear()
            self.dump.setPlaceholderText("No complete sector data available.")
        else:
            self.dump.setPlainText(sector_dump(sector.data))
