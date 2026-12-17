"""Compare selected RT-11 polygons with the actual sectors in a raw image."""

import pytest
from PyQt6.QtWidgets import QApplication, QWidget

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.disk_map import DiskMapView

from .disk_map_fixtures import rendered_sectors


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(
    "profile,spt,bps",
    [
        ("rt11_rx01", 26, 128),
        ("rt11_rx02", 26, 256),
        ("rt11_rx50", 10, 512),
        ("rt11_logical_494", 1, 512),
    ],
)
def test_selected_sectors_are_the_actual_file_blocks(tmp_path, profile, spt, bps):
    path = tmp_path / "disk.img"
    controller = DiskController()
    try:
        assert controller.format_disk_media(profile, file_path=str(path))
        payload = b"".join(bytes([n]) * 512 for n in range(81, 90))
        assert controller.write_file("/MAP.BIN", payload)
        controller.flush()
        units = controller.get_file_allocation_units("/MAP.BIN")
        assert len(units) == 9
        before = path.read_bytes()

        # Locate each block by its unique bytes, independently of the mapper.
        expected = {}
        for i in range(len(before) // bps):
            data = before[i * bps : (i + 1) * bps]
            if 81 <= data[0] <= 89 and len(set(data)) == 1:
                cylinder, index = divmod(i, spt)
                expected[cylinder, 0, index + 1] = units[data[0] - 81]
        assert len(expected) == len(payload) // bps

        parent = QWidget()
        rendered = rendered_sectors(
            DiskMapView(parent), controller, units=units, path="/MAP.BIN"
        )
        highlighted = set()
        for address, (_, color, tip) in rendered.items():
            if "★ Selected File:" in tip:
                highlighted.add(address)
                assert color == "#00ff00"
                assert f"Unit: {expected[address]}\n" in tip
            if "Type: Directory" in tip or "Type: Boot/Home/Reserved" in tip:
                assert "Unit:" not in tip
        assert highlighted == set(expected)
        assert path.read_bytes() == before
    finally:
        controller.close_disk()
