"""F45: rendered sectors follow cylinder-major addressing on every head."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication, QWidget

from fatfloppy.core.controller import DiskController
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat
from fatfloppy.gui.disk_map import DiskMapView

from .disk_map_fixtures import fat_oracle, rendered_sectors


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(
    "profile,head,heads,spt,cylinders",
    [
        ("ibm_5.25_160k", 0, 1, 8, 40),
        ("ibm_3.5_720k", 0, 2, 9, 80),
        ("ibm_3.5_720k", 1, 2, 9, 80),
    ],
)
def test_rendered_fat_addresses_and_regions(
    app, tmp_path, profile, head, heads, spt, cylinders
):
    del app
    path = tmp_path / "map.img"
    controller = DiskController()
    try:
        assert controller.format_disk_media(
            profile, file_path=str(path), disk_type="IMG"
        )
        payload = bytes(range(256)) * 6
        assert controller.write_file("/OWNER.BIN", payload)
        controller.flush()
        before = path.read_bytes()
        reserved, spf, root_lba, data_lba, files = fat_oracle(before)
        assert files["OWNER.BIN"][2] == payload
        assert controller.read_file("/OWNER.BIN") == payload
        occupied = set(files["OWNER.BIN"][1])
        parent = QWidget()
        view = DiskMapView(parent)
        rendered = rendered_sectors(view, controller, head)
        assert len(rendered) == cylinders * spt
        for (cylinder, side, sector_id), (lba, color, tooltip) in rendered.items():
            expected_lba = (cylinder * heads + side) * spt + sector_id - 1
            assert lba == expected_lba, tooltip
            if expected_lba < reserved:
                expected_color = "#ff0000"
            elif expected_lba < reserved + spf:
                expected_color = "#00ff00"
            elif expected_lba < root_lba:
                expected_color = "#0000ff"
            elif expected_lba < data_lba:
                expected_color = "#ffff00"
            elif expected_lba in occupied:
                expected_color = "#ff00ff"
            else:
                expected_color = "#808080"
            assert color == expected_color, tooltip
        assert path.read_bytes() == before
    finally:
        controller.close_disk()


@pytest.mark.parametrize("head", [0, 1])
@pytest.mark.parametrize("missing_track", [False, True])
def test_nonuniform_tracks_keep_cylinder_order_and_physical_ids(
    app, head, missing_track
):
    del app
    # Independent on-disk track order, including nonascending/custom IDs.
    tracks = [
        (0, 0, [12, 10, 11]),
        (0, 1, [7, 6]),
        (1, 0, [0]),
        (1, 1, [22, 20, 23, 21]),
        (2, 0, [42, 41]),
        (2, 1, [9, 8, 7]),
    ]
    if missing_track:
        tracks = [track for track in tracks if track[:2] != (1, 0)]
    formats = [
        TrackFormat(
            c,
            c,
            h,
            h,
            len(ids),
            "MFM",
            250,
            bytes_per_sector=512,
            sector_translation_table=ids,
        )
        for c, h, ids in tracks
    ]
    geometry = PhysicalFormat(
        cylinders=3,
        heads=2,
        rpm=300,
        heads_inverted=False,
        bytes_per_sector=512,
        track_formats=formats,
    )
    controller = SimpleNamespace(
        disk=object(), physical_format=geometry, filesystem=None
    )
    parent = QWidget()
    view = DiskMapView(parent)
    rendered = rendered_sectors(view, controller, head)
    expected = {}
    offset = 0
    for cylinder, side, ids in tracks:
        for logical_index, sector_id in enumerate(ids):
            if side == head:
                expected[cylinder, side, sector_id] = offset
                tooltip = rendered[cylinder, side, sector_id][2]
                assert f"Logical index on track: {logical_index}" in tooltip
                assert f"PhysSec:{sector_id} (physical sector ID)" in tooltip
            offset += 1
    assert {key: value[0] for key, value in rendered.items()} == expected
