"""Track starts use current dimensions while sector translation remains live."""

import copy

import pytest

from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat, _index_tracks


def _geometry():
    return PhysicalFormat(
        cylinders=3,
        heads=2,
        rpm=300,
        heads_inverted=True,
        bytes_per_sector=512,
        track_formats=[
            TrackFormat(
                0, 1, 0, 0, 3, "FM", 250, id_start=0, sector_translation_table=[0, 2, 1]
            ),
            TrackFormat(
                0,
                1,
                1,
                1,
                4,
                "FM",
                250,
                id_start=5,
                sector_translation_table=[8, 7, 5, 6],
            ),
            TrackFormat(2, 2, 0, 1, 2, "MFM", 500),
        ],
    )


def test_logical_and_byte_indexes_match_every_head_specific_sector():
    geometry = _geometry()
    by_track = [[0, 2, 1], [3, 2, 0, 1]] * 2 + [[0, 1]] * 2
    lba = 0
    for track, order in enumerate(by_track):
        cylinder, head = divmod(track, 2)
        base = lba * 512
        for sector, position in enumerate(order):
            assert geometry.lba_to_chs(lba) == (cylinder, head, sector)
            assert (
                geometry.chs_to_byte_offset(cylinder, head, sector)
                == base + position * 512
            )
            lba += 1
    assert geometry.total_sectors == lba
    assert geometry.total_bytes == lba * 512
    for bad in (-1, lba):
        with pytest.raises(ValueError, match="exceeds"):
            geometry.lba_to_chs(bad)


def test_raw_driver_shares_index_and_uses_replacement_geometry(tmp_path):
    original = _geometry()
    data = b"".join(bytes([i]) * 512 for i in range(original.total_sectors))
    driver = IMGImageDriver(str(tmp_path / "disk.img"), image_data=data)
    misses = _index_tracks.cache_info().misses
    driver.set_physical_format(original)
    assert driver.read_sector(0, 1, 0) == bytes([6]) * 512
    assert _index_tracks.cache_info().misses == misses

    # The driver owns a copy. Its table can change without changing track starts.
    original.track_formats[1].sector_translation_table.reverse()
    assert driver.read_sector(0, 1, 0) == bytes([6]) * 512
    driver.set_physical_format(original)
    assert driver.read_sector(0, 1, 0) == bytes([4]) * 512

    replacement = PhysicalFormat(
        3, 2, 300, False, 512, [TrackFormat(0, 2, 0, 1, 3, "FM", 250)]
    )
    driver.set_physical_format(replacement)
    assert driver.read_sector(1, 0, 0) == bytes([6]) * 512
    driver.write_sector(1, 0, 0, b"x" * 512)
    assert driver.image_data[6 * 512 : 7 * 512] == b"x" * 512


def test_in_place_changes_invalidate_track_ranges_and_sizes():
    geometry = _geometry()
    assert geometry.lba_to_chs(3) == (0, 1, 0)
    assert geometry.total_bytes == 18 * 512
    unchanged = copy.deepcopy(geometry)

    first = geometry.track_formats[0]
    first.sectors_per_track = 4
    first.sector_translation_table.append(3)
    assert geometry.lba_to_chs(3) == (0, 0, 3)
    assert geometry.chs_to_byte_offset(1, 0, 0) == 8 * 512
    assert unchanged.chs_to_byte_offset(1, 0, 0) == 7 * 512

    first.bytes_per_sector = 128
    assert geometry.total_bytes == 8 * 128 + 12 * 512
    assert geometry.chs_to_byte_offset(1, 0, 0) == 4 * 128 + 4 * 512
    with pytest.raises(NotImplementedError):
        geometry.lba_to_chs(0)

    geometry.heads = 1
    geometry.cylinders = 2
    assert geometry.total_bytes == 8 * 128
    first.track_end = 0
    geometry.track_formats[-1].track_start = 1
    assert geometry.total_bytes == 4 * 128 + 2 * 512
    assert geometry.chs_to_byte_offset(1, 0, 0) == 4 * 128


def test_incomplete_geometry_keeps_valid_prefix_readable():
    geometry = _geometry()
    geometry.track_formats.pop(1)
    assert geometry.chs_to_byte_offset(0, 0, 1) == 2 * 512
    with pytest.raises(ValueError, match="No TrackFormat for cylinder 0, head 1"):
        geometry.chs_to_byte_offset(1, 0, 0)
    with pytest.raises(ValueError, match="No TrackFormat"):
        geometry.lba_to_chs(0)
