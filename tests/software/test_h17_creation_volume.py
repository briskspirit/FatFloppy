"""Inspect the serialized SecM records of images formatted through the controller."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.h17 import H17ImageDriver

from .h17_fixtures import blocks, checksum


@pytest.mark.parametrize(
    "profile,volume", [("cpm_5.25_100k", 0), ("hdos_5.25_100k", 1)]
)
def test_new_h17_sector_volume_follows_filesystem(tmp_path, profile, volume):
    path = tmp_path / "created.h17disk"
    controller = DiskController()
    try:
        assert controller.format_disk_media(
            profile, file_path=str(path), disk_type="H17"
        )
    finally:
        controller.close_disk()

    metadata = blocks(path.read_bytes())[b"SecM"][1]
    assert len(metadata) == 400 * 16
    for index in range(400):
        cylinder, sector = divmod(index, 10)
        record = metadata[index * 16 : (index + 1) * 16]
        assert record[6:9] == bytes([0 if cylinder == 0 else volume, cylinder, sector])
        assert record[9] == checksum(record[6:9])
    reopened = H17ImageDriver(str(path))
    assert reopened.get_track_volumes(0, 0) == [0] * 10
    assert reopened.get_track_volumes(1, 0) == [volume] * 10
