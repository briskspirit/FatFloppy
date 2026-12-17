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


@pytest.mark.parametrize("size", [0, 128, 32768])
def test_new_h17_retains_confirmed_cpm_layout_without_guessing(tmp_path, size):
    c = DiskController()
    name = "cpm_5.25_100k"
    path = str(tmp_path / "sparse.h17disk")
    assert c.format_disk_media(name, file_path=path, disk_type="H17")
    data = bytes(range(128)) * (size // 128)
    if size:
        assert c.save_file_to_image("/FIRST.BIN", data)
    c.close_disk()
    assert c.open_disk(path)
    assert c.filesystem and c.filesystem.filesystem_type == "CPM"
    assert c._cached_format_name == name
    assert c.write_block_reason is None
    if size:
        assert c.read_file("/FIRST.BIN") == data
    else:
        assert c.list_directory_strict() == []
    assert c.import_file("/", "NEXT.BIN", b"N" * 128)
    c.close_disk()
    assert c.open_disk(path, format_info={"format_name": name})
    if size:
        assert c.read_file("/FIRST.BIN") == data
    assert c.read_file("/NEXT.BIN") == b"N" * 128
    c.close_disk()


def test_unconfirmed_or_incompatible_h17_layout_is_not_applied(tmp_path):
    from dataclasses import replace

    from fatfloppy.core.format_profile import cpm_profile_hint

    controller = DiskController()
    chosen = controller.known_formats["cpm_5.25_100k"]
    assert not cpm_profile_hint(
        replace(chosen, name="unconfirmed"), chosen.physical_format
    )
    path = tmp_path / "wrong-layout.h17disk"
    driver = H17ImageDriver(str(path))
    driver.format_h17(
        tracks=80,
        sides=2,
        scheme="cpm",
        comment="Created by FatFloppy"
        + cpm_profile_hint(chosen, chosen.physical_format),
    )
    driver.flush()
    assert controller.open_disk(str(path))
    assert controller._cached_format_name != chosen.name
    assert controller.physical_format.cylinders == 80
    assert controller.physical_format.heads == 2
    controller.close_disk()
