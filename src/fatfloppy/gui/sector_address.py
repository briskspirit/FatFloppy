"""Translate a map address without reading the medium."""

from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QSpinBox

from fatfloppy.core.disk import Disk


class SectorAddressDialog(QDialog):
    """Keep both representations in sync on nonuniform and sparse disks."""

    def __init__(self, disk: Disk, initial: int, parent=None):
        super().__init__(parent)
        self.disk = disk
        geometry = disk.physical_format
        self.setWindowTitle("Go to Sector")
        form = QFormLayout(self)
        self.lba = QSpinBox()
        self.lba.setRange(0, geometry.sector_count - 1)
        self.cylinder = QSpinBox()
        self.cylinder.setRange(0, geometry.cylinders - 1)
        self.head = QSpinBox()
        self.head.setRange(0, geometry.heads - 1)
        self.index = QSpinBox()
        self.preview = QLabel()
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.go = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.go.setText("Go")
        form.addRow("&LBA", self.lba)
        form.addRow("&Cylinder", self.cylinder)
        form.addRow("&Head", self.head)
        form.addRow("Sector &index (from 0)", self.index)
        form.addRow(self.preview)
        form.addRow(self.buttons)
        self.lba.valueChanged.connect(self._from_lba)
        for spin in (self.cylinder, self.head, self.index):
            spin.valueChanged.connect(self._from_chs)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.lba.setValue(initial)
        self._from_lba(self.lba.value())
        self.lba.selectAll()

    def _from_lba(self, lba):
        c, h, i = self.disk.physical_format.sector_chs(lba)
        with (
            QSignalBlocker(self.cylinder),
            QSignalBlocker(self.head),
            QSignalBlocker(self.index),
        ):
            self.cylinder.setValue(c)
            self.head.setValue(h)
            self.index.setMaximum(
                self.disk.physical_format.get_sectors_per_track(c, h) - 1
            )
            self.index.setValue(i)
        self._from_chs()

    def _from_chs(self):
        geometry = self.disk.physical_format
        c, h = self.cylinder.value(), self.head.value()
        try:
            count = geometry.get_sectors_per_track(c, h)
        except ValueError:
            count = 0
        self.index.setEnabled(count > 0)
        self.go.setEnabled(count > 0)
        if not count:
            self.preview.setText("No sectors on this track")
            return
        with QSignalBlocker(self.index):
            self.index.setMaximum(count - 1)
        lba = geometry.sector_lba(c, h, self.index.value())
        with QSignalBlocker(self.lba):
            self.lba.setValue(lba)
        info = self.disk.sector_info(lba)
        self.preview.setText(
            f"Sector ID {info.sector_id}  ·  {info.size:,} bytes  ·  {info.status}"
        )
