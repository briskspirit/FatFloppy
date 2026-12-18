"""Selecting a logical address on uneven media does not fetch its payload."""

import os
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.base_driver import DiskIODriver
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat
from fatfloppy.core.sectors import SectorMetadata
from fatfloppy.gui.sector_address import SectorAddressDialog


def test_jump_tracks_nonuniform_sides_and_gaps():
    app = QApplication.instance() or QApplication([])
    driver = Mock(spec=DiskIODriver)
    driver.describe_sector.return_value = SectorMetadata()
    driver.get_recorded_sector_size.return_value = None
    disk = Disk(driver)
    disk.set_geometry(
        PhysicalFormat(
            2,
            2,
            300,
            False,
            128,
            [
                TrackFormat(
                    0, 0, 0, 0, 3, "FM", 250, sector_translation_table=[9, 0, 3]
                ),
                TrackFormat(1, 1, 0, 0, 1, "MFM", 500, bytes_per_sector=256),
                TrackFormat(1, 1, 1, 1, 2, "MFM", 500, bytes_per_sector=512),
            ],
        )
    )
    dialog = SectorAddressDialog(disk, 1)
    assert dialog.index.value() == 1 and "ID 0 " in dialog.preview.text()
    dialog.head.setValue(1)
    assert not dialog.go.isEnabled()
    dialog.cylinder.setValue(1)
    assert dialog.go.isEnabled() and dialog.lba.value() == 5
    assert "512 bytes" in dialog.preview.text()
    dialog.head.setValue(0)
    assert dialog.index.value() == 0 and dialog.lba.value() == 3
    dialog.lba.setValue(2)
    assert dialog.cylinder.value() == 0 and dialog.index.value() == 2
    driver.read_sector.assert_not_called()
    dialog.close()
    app.processEvents()
