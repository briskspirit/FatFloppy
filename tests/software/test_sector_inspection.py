"""Addresses for the interactive map are ordinals, not byte offsets."""

from unittest.mock import Mock

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.base_driver import DiskIODriver
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat
from fatfloppy.core.sectors import SectorMetadata


@pytest.fixture
def disk():
    geometry = PhysicalFormat(
        2,
        2,
        300,
        True,
        512,
        [
            TrackFormat(0, 0, 0, 0, 3, "FM", 250, sector_translation_table=[8, 0, 6]),
            TrackFormat(1, 1, 0, 1, 2, "MFM", 500, bytes_per_sector=128),
        ],
    )
    driver = Mock(spec=DiskIODriver)
    driver.uses_physical_heads = True
    driver.describe_sector.return_value = SectorMetadata()
    driver.get_recorded_sector_size.return_value = None
    disk = Disk(driver)
    disk.set_geometry(geometry)
    return disk


def test_mixed_tracks_and_unformatted_sides_have_stable_addresses(disk):
    geometry = disk.physical_format
    expected = [(0, 0, i) for i in range(3)] + [
        (1, h, i) for h in range(2) for i in range(2)
    ]
    assert geometry.sector_count == len(expected)
    for lba, chs in enumerate(expected):
        assert geometry.sector_chs(lba) == chs
        assert geometry.sector_lba(*chs) == lba
    assert disk.sector_info(1).sector_id == 0
    assert disk.sector_info(3).size == 128
    disk.driver.read_sector.assert_not_called()
    for lba in (-1, 7):
        with pytest.raises(ValueError):
            disk.inspect_sector(lba)
    with pytest.raises(ValueError):
        geometry.sector_lba(0, 1, 0)
    with pytest.raises(ValueError):
        _ = geometry.total_sectors
    with pytest.raises(NotImplementedError):
        geometry.lba_to_chs(1)


def test_driver_head_and_recorded_size_are_the_same_for_metadata_and_read(disk):
    driver = disk.driver
    driver.describe_sector.return_value = SectorMetadata(
        0, frozenset({"damaged"}), "CRC"
    )
    driver.get_recorded_sector_size.return_value = 256
    driver.read_sector.return_value = bytes(256)
    result = disk.inspect_sector(6)
    driver.describe_sector.assert_called_once_with(1, 0, 1)
    driver.get_recorded_sector_size.assert_called_with(1, 0, 1)
    driver.read_sector.assert_called_once_with(1, 0, 1)
    assert (result.info.lba, result.info.head, result.info.index) == (6, 1, 1)
    assert result.info.sector_id == 0 and result.info.size == 256
    assert result.info.status == "damaged" and result.info.detail == "CRC"
    assert result.data == bytes(256)


@pytest.mark.parametrize("flag", ["truncated", "missing", "unreadable"])
def test_synthesized_bytes_are_never_read(disk, flag):
    disk.driver.describe_sector.return_value = SectorMetadata(flags=frozenset({flag}))
    assert disk.inspect_sector(0).data is None
    disk.driver.read_sector.assert_not_called()


@pytest.mark.parametrize("payload", [b"x" * 127, b"x" * 129, OSError("drive off")])
def test_no_padding_truncation_or_stale_data(disk, payload):
    disk.driver.read_sector.side_effect = [payload]
    result = disk.inspect_sector(3)
    assert result.data is None and not result.info.readable
    assert result.info.detail
