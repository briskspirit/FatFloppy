"""A read-only, byte-addressed view separate from both file viewers."""

from typing import Optional

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QApplication,
    QDockWidget,
    QLabel,
    QPlainTextEdit,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from fatfloppy.core.sectors import DecodedSector

ROW_BYTES = 8


def sector_dump(data: bytes) -> str:
    """Fit the offset, eight hex bytes and matching ASCII in a narrow dock."""
    lines = []
    for start in range(0, len(data), ROW_BYTES):
        row = data[start : start + ROW_BYTES]
        text = "".join(chr(value) if 32 <= value < 127 else "." for value in row)
        lines.append(f"{start:04X}  {row.hex(' ').upper():23}  {text}")
    return "\n".join(lines)


class SectorInspector(QDockWidget):
    def __init__(self, parent):
        super().__init__("Sector Inspector", parent)
        self.setObjectName("SectorInspectorDock")
        pane = QWidget()
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(6, 2, 6, 6)
        layout.setSpacing(4)
        self.tools = QToolBar()
        self.tools.setMovable(False)
        self.tools.setStyleSheet("QToolBar { border: none; }")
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
        self.dump.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.dump, 1)
        self.setWidget(pane)
        self.sector: Optional[DecodedSector] = None
        self.clear()

    def sizeHint(self) -> QSize:  # noqa: N802
        size = super().sizeHint()
        size.setHeight(self.dump.fontMetrics().lineSpacing() * 16 + 105)
        return size

    def copy_hex(self):
        if self.sector and self.sector.data is not None:
            QApplication.clipboard().setText(self.sector.data.hex(" ").upper())

    def clear(self):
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
