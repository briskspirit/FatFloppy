"""Manual physical profiles must respect the filesystem already on disk."""

from dataclasses import replace

import pytest

from fatfloppy.core.controller import DiskController

from .greaseweazle_media import MemoryDrive

PROFILE = "ibm_3.5_720k"


def _mount(monkeypatch, *, with_bpb=True, valid_fats=True, **changes):
    controller = DiskController()
    profile = controller.known_formats[PROFILE]
    geometry = profile.physical_format
    bpb = replace(profile.filesystem_config, **changes)
    assert bpb.is_valid()
    data = bytearray(geometry.total_bytes)
    if with_bpb:
        data[:512] = bpb.to_bytes()
    if valid_fats:
        for i in range(bpb.num_fats):
            start = (bpb.reserved_sectors + i * bpb.sectors_per_fat) * 512
            data[start : start + 3] = bytes([bpb.media_descriptor, 255, 255])
    drive = MemoryDrive(monkeypatch, geometry, data)
    assert controller.open_disk(
        None,
        "physical",
        format_info={"format_name": PROFILE},
        allow_physical_writes=True,
    )
    return controller, drive


@pytest.mark.parametrize(
    "changes",
    [
        {"root_entries": 128},
        {"sectors_per_cluster": 4},
        {"reserved_sectors": 2},
        {"sectors_per_fat": 4},
        {"num_fats": 1},
    ],
)
def test_same_geometry_different_fat_offsets_are_read_only(monkeypatch, changes):
    c, drive = _mount(monkeypatch, **changes)
    bpb = c.filesystem.boot_sector
    for key, value in changes.items():
        assert getattr(bpb, key) == value
    assert c.filesystem.data_area_start_offset == (
        (bpb.reserved_sectors + bpb.num_fats * bpb.sectors_per_fat) * 512
        + bpb.root_entries * 32
    )
    with pytest.raises(PermissionError, match="FAT layout differs"):
        c.import_file("/", "X.TXT", b"would overwrite an unrelated sector")
    with pytest.raises(PermissionError, match="FAT layout differs"):
        c.driver.write_sector(0, 0, 0, bytes(512))
    c.close_disk()
    assert not drive.writes


def test_manual_fat_geometry_conflict_keeps_only_raw_access(monkeypatch):
    c, drive = _mount(monkeypatch, num_heads=1)
    assert c.filesystem is None
    assert "boot sector conflicts" in c.driver.write_block_reason
    assert c.disk.read_sector(0, 0, 0)
    c.close_disk()
    assert not drive.writes


@pytest.mark.parametrize("with_bpb", [True, False])
def test_matching_or_independently_reconstructed_fat_is_writable(monkeypatch, with_bpb):
    c, drive = _mount(monkeypatch, with_bpb=with_bpb)
    assert not c.write_block_reason
    assert c.import_file("/", "HELLO.TXT", b"hello")
    c.close_disk()
    assert drive.writes
    assert c.open_disk(None, "physical", format_info={"format_name": PROFILE})
    assert c.read_file("/HELLO.TXT") == b"hello"
    c.close_disk()


def test_manually_selected_fat_cannot_authorize_blank_disk(monkeypatch):
    c, drive = _mount(monkeypatch, with_bpb=False, valid_fats=False)
    assert "Could not confirm the FAT layout" in c.write_block_reason
    c.close_disk()
    assert not drive.writes
