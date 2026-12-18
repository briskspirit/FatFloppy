"""Exercise retained Teledisk evidence independently of filesystem padding."""

import struct

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.teledisk import TD0ImageDriver

from .imd_fixtures import _td0_crc


def _record(sector_id, payload, *, flags=0, method=0, block=None, bad_crc=False):
    code = len(payload).bit_length() - 8
    crc = (_td0_crc(payload) & 255) ^ int(bad_crc)
    header = bytes([0, 0, sector_id, code, flags, crc])
    if flags & 0x30:
        return header
    if block is None:
        block = payload
    return header + struct.pack("<HB", len(block) + 1, method) + block


def _open(tmp_path, *records):
    header = b"TD" + bytes([0, 0, 21, 0, 3, 0, 0, 1])
    track = bytes([len(records), 0, 0])
    raw = header + _td0_crc(header).to_bytes(2, "little")
    raw += track + bytes([_td0_crc(track) & 255]) + b"".join(records) + b"\xff"
    path = tmp_path / "inspect.td0"
    path.write_bytes(raw)
    driver = TD0ImageDriver(str(path))
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    return disk


def test_mixed_sector_records_use_sorted_ids_with_capture_flags(tmp_path):
    disk = _open(
        tmp_path,
        _record(27, b"AB" * 128, flags=0x06, method=1, block=b"\x80\0AB"),
        _record(0, bytes(128)),
        _record(15, b"CD" * 64, flags=0x01, method=2, block=b"\x01\x40CD"),
    )
    zero = disk.inspect_sector(0)
    assert zero.info.sector_id == 0 and not zero.info.flags
    assert zero.data == bytes(128)
    rle = disk.inspect_sector(1)
    assert rle.info.sector_id == 15 and rle.data == b"CD" * 64
    assert rle.info.flags == {"compressed", "duplicate"}
    pattern = disk.inspect_sector(2)
    assert (pattern.info.sector_id, pattern.info.size) == (27, 256)
    assert pattern.info.flags == {"compressed", "deleted", "damaged"}
    assert pattern.data == b"AB" * 128


@pytest.mark.parametrize("flags", [0x10, 0x20, 0x30])
def test_omitted_data_excludes_synthesized_zeroes(tmp_path, monkeypatch, flags):
    disk = _open(tmp_path, _record(1, bytes(128), flags=flags))
    assert disk.read_sector(0, 0, 0) == bytes(128)
    monkeypatch.setattr(
        disk.driver, "read_sector", lambda *_: pytest.fail("unexpected read")
    )
    sector = disk.inspect_sector(0)
    assert "missing" in sector.info.flags
    assert sector.data is None


@pytest.mark.parametrize(
    "method,block", [(0, b"AB"), (1, b"\x01\0AB"), (2, b"\x01\x01AB")]
)
def test_short_decodes_are_excluded_even_with_a_matching_padded_crc(
    tmp_path, method, block
):
    padded = b"AB" + bytes(126)
    disk = _open(tmp_path, _record(1, padded, method=method, block=block))
    assert disk.read_sector(0, 0, 0) == padded
    sector = disk.inspect_sector(0)
    assert "truncated" in sector.info.flags
    assert sector.data is None


def test_every_crc_mismatch_is_visible_even_after_first_warning(tmp_path):
    disk = _open(
        tmp_path, *[_record(n, bytes([n]) * 128, bad_crc=True) for n in (1, 2)]
    )
    for index in (0, 1):
        sector = disk.inspect_sector(index)
        assert sector.info.flags == {"damaged"}
        assert "CRC" in sector.info.detail
        assert sector.data == bytes([index + 1]) * 128


def test_discarded_duplicate_cannot_change_retained_record_status(tmp_path):
    disk = _open(
        tmp_path,
        _record(7, b"A" * 128),
        _record(7, bytes(256), flags=0x06, method=1, block=b"\x01\0ZZ"),
    )
    sector = disk.inspect_sector(0)
    assert sector.info.flags == {"duplicate"}
    assert sector.info.size == 128 and sector.data == b"A" * 128
