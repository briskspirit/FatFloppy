"""Inspect the selected ImageDisk record without treating absent bytes as zeroes."""

import struct

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.imd import IMDImageDriver

from .imd_fixtures import encode_imd


def _open(tmp_path, raw):
    path = tmp_path / "inspect.imd"
    path.write_bytes(raw)
    driver = IMDImageDriver(str(path))
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    return disk


@pytest.mark.parametrize(
    "kind,flags",
    [
        (0, {"missing"}),
        (1, set()),
        (2, {"compressed"}),
        (3, {"deleted"}),
        (4, {"compressed", "deleted"}),
        (5, {"damaged"}),
        (6, {"damaged", "compressed"}),
        (7, {"damaged", "deleted"}),
        (8, {"damaged", "deleted", "compressed"}),
    ],
)
def test_mixed_sizes_and_sparse_ids_preserve_record_flags(tmp_path, kind, flags):
    # The 256-byte record with ID 0 follows ID 37 on the track.
    raw = b"IMD 1.18: inspection\r\n\x1a" + bytes([5, 0, 0, 2, 255, 37, 0])
    raw += struct.pack("<HH", 128, 256) + b"\x01" + b"A" * 128 + bytes([kind])
    if kind:
        raw += bytes(256 if kind % 2 else 1)
    disk = _open(tmp_path, raw)
    first = disk.inspect_sector(0)
    assert (first.info.sector_id, first.info.size, first.info.flags) == (0, 256, flags)
    assert first.data == (bytes(256) if kind else None)
    assert disk.read_sector(0, 0, 0) == bytes(256)
    other = disk.inspect_sector(1)
    assert (other.info.sector_id, other.info.size, other.data) == (37, 128, b"A" * 128)


@pytest.mark.parametrize("duplicate", ["track", "sector"])
def test_duplicate_recovery_reports_last_record_only_where_ambiguous(
    tmp_path, duplicate
):
    tracks = [{"cylinder": 0, "ids": [2], "payloads": [b"A" * 128]}]
    if duplicate == "track":
        tracks.append({"cylinder": 1, "ids": [8], "payloads": [b"B" * 128]})
        tracks.append({"cylinder": 1, "ids": [8], "payloads": [b"C" * 128]})
    else:
        tracks.append(
            {"cylinder": 1, "ids": [8, 8], "payloads": [b"B" * 128, b"C" * 128]}
        )
    disk = _open(tmp_path, encode_imd(tracks))
    assert not disk.sector_info(0).flags
    duplicate_record = disk.inspect_sector(1)
    assert duplicate_record.info.flags == {"duplicate"}
    assert duplicate_record.data == b"C" * 128


def test_pending_bytes_replace_errors_and_keep_the_deleted_mark(tmp_path):
    raw = b"IMD 1.18: inspection\r\n\x1a" + bytes([5, 0, 0, 1, 0, 3, 8, 0])
    disk = _open(tmp_path, raw)
    replacement = bytes(range(128))
    disk.driver.write_sector(0, 0, 0, replacement)
    pending = disk.inspect_sector(0)
    assert pending.data == replacement
    assert pending.info.flags == {"modified", "deleted"}
    disk.flush()
    assert disk.sector_info(0).flags == {"deleted"}


def test_incomplete_payload_is_excluded_without_reading_padding(tmp_path, monkeypatch):
    raw = encode_imd([{"cylinder": 0, "ids": [21], "payloads": [b"A" * 128]}])
    disk = _open(tmp_path, raw)
    disk.driver.image_data.pop()
    monkeypatch.setattr(
        disk.driver, "read_sector", lambda *_: pytest.fail("unexpected read")
    )
    sector = disk.inspect_sector(0)
    assert sector.info.flags == {"truncated"}
    assert sector.data is None
