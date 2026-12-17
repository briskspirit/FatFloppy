"""Compare CP/M sectors, colors and tooltips with independently located file bytes."""

import pytest
from PyQt6.QtWidgets import QApplication, QWidget

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.disk_map import DiskMapView

from .disk_map_fixtures import rendered_sectors


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(
    "profile,spt,bps,system_tracks,block_size,dir_blocks",
    [
        ("cpm_5.25_mits_mini_70k", 16, 128, 4, 1024, 1),
        ("cpm_5.25_100k", 10, 256, 3, 1024, 2),
        ("cpm_8_sssd_250k_interleave6", 26, 128, 2, 1024, 2),
        ("cpm_8_ssdd_imsai_mixed", 26, 256, 2, 2048, 1),
    ],
)
def test_cpm_map_respects_record_size_and_skew(
    tmp_path, profile, spt, bps, system_tracks, block_size, dir_blocks
):
    path = tmp_path / "disk.img"
    controller = DiskController()
    try:
        assert controller.format_disk_media(profile, file_path=str(path))
        payload = b"".join(bytes([n]) * block_size for n in range(81, 86))
        assert controller.write_file("/MAP.BIN", payload)
        controller.flush()
        units = controller.get_file_allocation_units("/MAP.BIN")
        assert units == list(range(dir_blocks, dir_blocks + 5))
        before = path.read_bytes()

        expected = {}
        offset = 0
        for cylinder in range(controller.physical_format.cylinders):
            size = 128 if profile.endswith("mixed") and cylinder == 0 else bps
            for sector_id in range(1, spt + 1):
                data = before[offset : offset + size]
                offset += size
                if 81 <= data[0] <= 85 and len(set(data)) == 1:
                    expected[cylinder, 0, sector_id] = units[data[0] - 81]
        assert offset == len(before)
        assert len(expected) == len(payload) // bps

        parent = QWidget()
        rendered = rendered_sectors(
            DiskMapView(parent), controller, units=units, path="/MAP.BIN"
        )
        highlighted = set()
        directory = set()
        for address, (_, color, tip) in rendered.items():
            if "★ Selected File:" in tip:
                highlighted.add(address)
                assert address in expected
                assert color == "#00ff00"
                assert "Type: Used Data Block" in tip
                assert f"Unit: {expected[address]}\n" in tip
            elif "Type: Directory" in tip:
                directory.add(address)
                assert "Unit:" not in tip
            if address[0] < system_tracks:
                assert "Type: System Tracks" in tip
                assert "Unit:" not in tip

        assert highlighted == set(expected)
        assert len(directory) == dir_blocks * block_size // bps
        if profile == "cpm_5.25_mits_mini_70k":
            assert directory == {(4, 0, i) for i in range(1, 17, 2)}
        assert path.read_bytes() == before
    finally:
        controller.close_disk()
