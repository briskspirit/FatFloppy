"""H17 inspection distinguishes capture status from the logical payload address."""

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.h17 import H17ImageDriver

from .h17_fixtures import ORDER, blocks, make_draft, make_v2


def _open(tmp_path, image):
    path = tmp_path / "inspect.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    return disk


def test_zero_based_inferred_ids_without_capture_metadata(tmp_path):
    image, payload = make_v2(sides=2, metadata=False)
    disk = _open(tmp_path, image)
    info = disk.sector_info(10)
    assert (info.cylinder, info.head, info.index, info.sector_id) == (0, 1, 0, 0)
    assert info.flags == {"inferred"}
    assert not disk.driver.sector_cache
    assert disk.inspect_sector(10).data == payload[10 * 256 : 11 * 256]


@pytest.mark.parametrize(
    "status,valid_bytes,flag,readable",
    [
        (0, 256, None, True),
        (0x20, 256, "damaged", True),
        (0x40, 256, "unreadable", False),
        (0, 143, "truncated", False),
    ],
)
def test_capture_status_and_valid_bytes_use_logical_offset(
    tmp_path, status, valid_bytes, flag, readable
):
    raw, payload = make_v2()
    image = bytearray(raw)
    record = blocks(raw)[b"SecM"][0] + ORDER.index(5) * 16
    image[record + 4] = status
    image[record + 12 : record + 14] = valid_bytes.to_bytes(2, "big")
    disk = _open(tmp_path, image)
    assert not disk.sector_info(1).flags
    result = disk.inspect_sector(5)
    assert (result.info.index, result.info.sector_id) == (5, 5)
    assert result.info.flags == ({flag} if flag else set())
    assert result.info.readable is readable
    assert result.data == (payload[5 * 256 : 6 * 256] if readable else None)
    assert bool(disk.driver.sector_cache) is readable


def test_damaged_header_id_does_not_redirect_the_read(tmp_path):
    raw, payload = make_v2()
    image = bytearray(raw)
    record = blocks(raw)[b"SecM"][0] + ORDER.index(1) * 16
    image[record + 8] = 99
    result = _open(tmp_path, image).inspect_sector(1)
    assert result.info.sector_id == 99
    assert result.info.flags == {"damaged"}
    assert result.data == payload[256:512]


def test_draft_status_excludes_record_length_and_gap(tmp_path):
    raw, offsets = make_draft()
    image = bytearray(raw)
    # First record starts with 0x12, file position, status, length, gap.
    record = image.index(b"\x12\x00\x00\x01\x5e")
    image[record + 2] = 0x20
    disk = _open(tmp_path, image)
    assert disk.driver.get_sector_status(0, 0, 0) == 0x20
    assert disk.sector_info(0).flags == {"damaged"}
    assert not disk.sector_info(1).flags
    offset = offsets[(0, 0, 1)]
    assert disk.inspect_sector(1).data == raw[offset : offset + 256]


def test_absent_draft_data_sync_cannot_expose_filler_bytes(tmp_path):
    raw, offsets = make_draft()
    image = bytearray(raw)
    start = offsets[(0, 0, 0)]
    image[start - 1 : start + 257] = bytes(258)
    disk = _open(tmp_path, image)
    result = disk.inspect_sector(0)
    assert "unreadable" in result.info.flags
    assert result.data is None
    assert disk.read_sector(0, 0, 0) == bytes(256)
