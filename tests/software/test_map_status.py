"""The map can show recording errors without reading any sector contents."""

import os
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QGraphicsPolygonItem, QWidget

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.base_driver import DiskIODriver
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat
from fatfloppy.core.sectors import SectorMetadata
from fatfloppy.gui.disk_map import DiskMapView

from .disk_map_fixtures import rendered_sectors


def test_unknown_filesystem_still_shows_ids_sizes_and_damage():
    app = QApplication.instance() or QApplication([])
    driver = Mock(spec=DiskIODriver)
    driver.get_recorded_sector_size.return_value = 128
    driver.describe_sector.side_effect = [
        SectorMetadata(7, frozenset({"compressed"})),
        SectorMetadata(0, frozenset({"damaged"}), "bad CRC"),
        SectorMetadata(3, frozenset({"missing"})),
    ]
    geometry = PhysicalFormat(
        1, 1, 300, False, 512, [TrackFormat(0, 0, 0, 0, 3, "FM", 250)]
    )
    disk = Disk(driver)
    disk.set_geometry(geometry)
    controller = SimpleNamespace(disk=disk, physical_format=geometry, filesystem=None)
    parent = QWidget()
    view = DiskMapView(parent)
    sectors = rendered_sectors(view, controller)
    assert "128 bytes · compressed" in sectors[0, 0, 7][2]
    assert "bad CRC" in sectors[0, 0, 0][2]
    assert "missing" in sectors[0, 0, 3][2]
    for item in view.scene.items():
        if isinstance(item, QGraphicsPolygonItem):
            damaged = not item.toolTip().startswith("LBA: 0")
            assert (item.brush().style() == Qt.BrushStyle.TexturePattern) == damaged
    driver.read_sector.assert_not_called()
    assert app is not None
