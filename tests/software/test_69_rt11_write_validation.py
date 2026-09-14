"""Unsafe RT-11 allocation models must fail before any image write."""

import struct

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.filesystems.formats.rt11_formats import RT11_FORMATS
from fatfloppy.core.filesystems.rt11_fs import RT11Filesystem
from fatfloppy.core.rt11_layout import E_EOS, E_MPTY, E_PERM, encode_home_block

BLOCK = 512
TOTAL = 494


def make_volume(tmp_path, gap=0, uncovered=0):
    """Build independent little-endian directory bytes, without its serializer."""
    raw = bytearray(TOTAL * BLOCK)
    raw[BLOCK : 2 * BLOCK] = encode_home_block(volume_id="PREFLIGHT")

    # Compute each word independently from the on-disk 40-character alphabet.
    def word(text):
        alphabet = " ABCDEFGHIJKLMNOPQRSTUVWXYZ$.%0123456789"
        a, b, c = (alphabet.index(ch) for ch in text.ljust(3))
        return (a * 40 + b) * 40 + c

    struct.pack_into("<5H", raw, 6 * BLOCK, 2, 2, 2, 0, 10)
    struct.pack_into(
        "<7H",
        raw,
        6 * BLOCK + 10,
        E_PERM,
        word("FIL"),
        word("E1"),
        word("DAT"),
        5,
        0,
        0,
    )
    struct.pack_into("<H", raw, 6 * BLOCK + 24, E_EOS)
    start2 = 15 + gap
    struct.pack_into("<5H", raw, 8 * BLOCK, 2, 0, 0, 0, start2)
    struct.pack_into(
        "<7H", raw, 8 * BLOCK + 10, E_MPTY, 0, 0, 0, TOTAL - start2 - uncovered, 0, 0
    )
    struct.pack_into("<H", raw, 8 * BLOCK + 24, E_EOS)
    raw[10 * BLOCK : 15 * BLOCK] = b"O" * (5 * BLOCK)
    path = tmp_path / "rt11.img"
    path.write_bytes(raw)
    driver = IMGImageDriver(str(path))
    disk = Disk(driver)
    disk.set_geometry(RT11_FORMATS["rt11_logical_494"].physical_format)
    fs = RT11Filesystem(disk)
    fs._initialize()
    assert fs.read_file("/FILE1.DAT") == b"O" * (5 * BLOCK)
    return fs, path


def patch_word(fs, block, offset, value):
    data = bytearray(fs._read_block(block))
    struct.pack_into("<H", data, offset, value)
    fs._write_block(block, bytes(data))
    fs.disk.flush()


DAMAGE = {
    "overlapping_runs": (8, 8, 13),
    "data_over_directory": (6, 8, 8),
    "run_over_device": (8, 18, TOTAL),
    "cycle": (8, 2, 1),
    "out_of_range_link": (8, 2, 3),
    "missing_end_marker": (8, 24, 0),
    "invalid_segment_count": (6, 0, 0),
    "conflicting_allocation_status": (8, 10, E_MPTY | E_PERM),
}


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize(
    "operation", ["create", "replace", "delete", "delete_recursive"]
)
def test_damaged_model_cannot_mutate_any_sector(tmp_path, damage, operation):
    fs, path = make_volume(tmp_path)
    # Revalidate bytes at mutation time even if detection already succeeded.
    patch_word(fs, *DAMAGE[damage])
    before = path.read_bytes()
    original_listing = fs.list_directory("/")
    original_payload = fs.read_file("/FILE1.DAT")
    if operation == "delete_recursive":
        assert fs.delete_recursive("/FILE1.DAT") is False
    else:
        with pytest.raises(ValueError):
            if operation == "delete":
                fs.delete("/FILE1.DAT")
            else:
                fs.write_file(
                    "/FILE1.DAT" if operation == "replace" else "/NEW.DAT", b"N" * BLOCK
                )
    assert b"".join(fs._read_block(block) for block in range(TOTAL)) == before
    assert fs.list_directory("/") == original_listing
    assert fs.read_file("/FILE1.DAT") == original_payload
    fs.disk.flush()
    assert path.read_bytes() == before


def test_overlapping_image_is_readable_but_cannot_be_written_on_fresh_open(tmp_path):
    fs, path = make_volume(tmp_path)
    patch_word(fs, 8, 8, 13)
    reopened = RT11Filesystem(fs.disk)
    assert reopened.get_validity_score() >= reopened.validity_threshold
    assert reopened.check() is False
    before = path.read_bytes()
    with pytest.raises(ValueError, match="overlap"):
        reopened.write_file("/NEW.DAT", b"N" * BLOCK)
    assert reopened.read_file("/FILE1.DAT") == b"O" * (5 * BLOCK)
    fs.disk.flush()
    assert path.read_bytes() == before


@pytest.mark.parametrize("gap,uncovered", [(0, 0), (2, 0), (0, 10), (2, 10)])
def test_healthy_gaps_and_oversized_container_remain_writable(tmp_path, gap, uncovered):
    fs, path = make_volume(tmp_path, gap=gap, uncovered=uncovered)
    before = path.read_bytes()
    assert fs.check() is True
    fs.write_file("/NEW.DAT", b"N" * BLOCK)
    fs.write_file("/NEW.DAT", b"R" * BLOCK)
    assert fs.read_file("/NEW.DAT") == b"R" * BLOCK
    fs.delete("/NEW.DAT")
    assert [entry.name for entry in fs.list_directory("/")] == ["FILE1.DAT"]
    assert fs.read_file("/FILE1.DAT") == b"O" * (5 * BLOCK)
    assert fs.check() is True
    raw = path.read_bytes()
    assert (
        raw[15 * BLOCK : (15 + gap) * BLOCK] == before[15 * BLOCK : (15 + gap) * BLOCK]
    )
    if uncovered:
        assert raw[-uncovered * BLOCK :] == before[-uncovered * BLOCK :]
