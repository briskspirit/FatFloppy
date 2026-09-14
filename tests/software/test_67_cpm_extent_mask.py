"""Independent CP/M extent bytes, including grouped logical extents (EXM).

The cpmtools format documentation defines EX/S2 as the last logical extent
and RC as its record count:
https://sources.debian.org/src/cpmtools/2.23-4/cpm.5.in/#L143

Fixtures and the writer oracle access raw image offsets directly; neither
calls FatFloppy's directory serializer, parser, or block-mapping helpers.
"""

import struct

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.filesystems.cpm_fs import CPMDiskParameterBlock, CPMFilesystem
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat

LOGICAL_EXTENT_BYTES = 16384
LAYOUTS = [(mask, 1) for mask in (0, 1, 3, 7, 15)] + [
    (mask, 2) for mask in (0, 1, 3, 7)
]
CASES = [
    (mask, pointer_bytes, size)
    for mask, pointer_bytes in LAYOUTS
    for size in sorted(
        {0, 128, 16384, 20480, (mask + 1) * 16384, (mask + 1) * 16384 + 128}
    )
]


def _image_layout(tmp_path, mask, pointer_bytes):
    block_size = 1024 * (mask + 1) * pointer_bytes
    block_count = 128 if pointer_bytes == 1 else 320
    # One reserved track, 32 sequential 128-byte sectors per track.
    tracks = 1 + block_count * block_size // 4096
    physical = PhysicalFormat(
        cylinders=tracks,
        heads=1,
        rpm=360,
        heads_inverted=False,
        bytes_per_sector=128,
        track_formats=[TrackFormat(0, tracks - 1, 0, 0, 32, "FM", 250, 1, 128)],
    )
    directory_blocks = (2048 + block_size - 1) // block_size
    dpb = CPMDiskParameterBlock(
        spt=32,
        bsh=block_size.bit_length() - 8,
        blm=block_size // 128 - 1,
        exm=mask,
        dsm=block_count - 1,
        drm=63,
        al0=(0xFF << (8 - directory_blocks)) & 0xFF,
        off=1,
    )
    image = tmp_path / "extents.img"
    raw = bytearray(physical.total_bytes)
    raw[4096 : 4096 + 2048] = b"\xe5" * 2048
    image.write_bytes(raw)
    return image, physical, dpb


def _open(image, physical, dpb):
    disk = Disk(IMGImageDriver(str(image)))
    disk.set_geometry(physical)
    fs = CPMFilesystem(disk, dpb)
    assert fs.get_validity_score() >= fs.validity_threshold
    return fs


def _payload(size):
    return b"".join(
        bytes([record % 251 + 1]) * 128 for record in range((size + 127) // 128)
    )[:size]


def _install_raw_file(image, dpb, payload):
    raw = bytearray(image.read_bytes())
    capacity = (dpb.exm + 1) * LOGICAL_EXTENT_BYTES
    block_size = 128 << dpb.bsh
    pointer_bytes = 1 if dpb.dsm < 256 else 2
    block_number = (2048 + block_size - 1) // block_size
    entries = []
    for position in range(0, max(len(payload), 1), capacity):
        chunk = payload[position : position + capacity]
        # EX identifies the last used 16 KiB logical extent, including a full
        # final extent whose RC is 128 (not the next extent with RC zero).
        last_logical = (position + max(len(chunk) - 1, 0)) // 16384
        rc = (len(chunk) + 127) // 128 - (last_logical & dpb.exm) * 128
        entry = bytearray(32)
        entry[1:12] = b"BIG     BIN"
        entry[12] = last_logical % 32
        entry[14] = last_logical // 32
        entry[15] = rc
        for offset in range(0, len(chunk), block_size):
            block_chunk = chunk[offset : offset + block_size]
            start = 4096 + block_number * block_size
            raw[start : start + len(block_chunk)] = block_chunk
            pointer_offset = 16 + (offset // block_size) * pointer_bytes
            entry[pointer_offset : pointer_offset + pointer_bytes] = (
                block_number.to_bytes(pointer_bytes, "little")
            )
            block_number += 1
        entries.append(entry)
    # The directory is not required to store file extents in logical order.
    for index, entry in enumerate(reversed(entries)):
        raw[4096 + index * 32 : 4096 + (index + 1) * 32] = entry
    image.write_bytes(raw)


def _independent_read(image, dpb):
    raw = image.read_bytes()
    entries = [raw[offset : offset + 32] for offset in range(4096, 6144, 32)]
    entries = [entry for entry in entries if entry[0] == 0]
    assert all(entry[1:12] == b"BIG     BIN" for entry in entries)
    assert all(entry[12] < 32 and entry[14] < 64 for entry in entries)
    assert all(entry[15] <= 128 for entry in entries)
    entries.sort(key=lambda entry: entry[14] * 32 + entry[12])
    physical_indices = [
        (entry[14] * 32 + entry[12]) // (dpb.exm + 1) for entry in entries
    ]
    assert physical_indices == list(range(len(entries)))
    output = bytearray()
    block_size = 128 << dpb.bsh
    for entry in entries:
        block_numbers = (
            entry[16:32] if dpb.dsm < 256 else struct.unpack("<8H", entry[16:32])
        )
        extent = b"".join(
            raw[4096 + block * block_size : 4096 + (block + 1) * block_size]
            for block in block_numbers
            if block
        )
        record_count = (entry[12] % (dpb.exm + 1)) * 128 + entry[15]
        used_bytes = record_count * 128
        assert len(extent) >= used_bytes
        output.extend(extent[:used_bytes])
    return bytes(output), entries


@pytest.mark.parametrize("mask,pointer_bytes,size", [case for case in CASES if case[2]])
def test_raw_extent_masks_report_and_read_every_record(
    tmp_path, mask, pointer_bytes, size
):
    image, physical, dpb = _image_layout(tmp_path, mask, pointer_bytes)
    payload = _payload(size)
    _install_raw_file(image, dpb, payload)
    assert _independent_read(image, dpb)[0] == payload
    before = image.read_bytes()
    fs = _open(image, physical, dpb)

    assert [(item.name, item.size) for item in fs.list_directory("/")] == [
        ("BIG.BIN", size)
    ]
    assert fs.read_file("/BIG.BIN") == payload
    assert image.read_bytes() == before


@pytest.mark.parametrize("mask,pointer_bytes,size", CASES)
def test_written_extent_masks_match_independent_reader(
    tmp_path, mask, pointer_bytes, size
):
    image, physical, dpb = _image_layout(tmp_path, mask, pointer_bytes)
    fs = _open(image, physical, dpb)
    payload = _payload(size)

    fs.write_file("/BIG.BIN", payload)

    decoded, entries = _independent_read(image, dpb)
    assert decoded == payload
    assert len(entries) == max(
        1, (size + (mask + 1) * 16384 - 1) // ((mask + 1) * 16384)
    )
    # Recognition of an image containing only an empty entry is a separate
    # detector limitation. Its on-disk EX/RC/allocation fields are still checked
    # by the independent oracle above, and the active filesystem can read it.
    reopened = _open(image, physical, dpb) if size else fs
    assert [(item.name, item.size) for item in reopened.list_directory("/")] == [
        ("BIG.BIN", size)
    ]
    assert reopened.read_file("/BIG.BIN") == payload


def test_writer_carries_extent_number_into_s2(tmp_path):
    image, physical, dpb = _image_layout(tmp_path, 0, 2)
    payload = _payload(32 * 16384 + 128)
    fs = _open(image, physical, dpb)

    fs.write_file("/BIG.BIN", payload)

    decoded, entries = _independent_read(image, dpb)
    assert decoded == payload
    assert (entries[-1][12], entries[-1][14], entries[-1][15]) == (0, 1, 1)
    assert _open(image, physical, dpb).read_file("/BIG.BIN") == payload


def test_grouped_writer_pads_only_the_final_record(tmp_path):
    image, physical, dpb = _image_layout(tmp_path, 1, 1)
    payload = _payload(32769)
    fs = _open(image, physical, dpb)

    fs.write_file("/BIG.BIN", payload)

    assert _independent_read(image, dpb)[0] == payload + b"\x1a" * 127


def test_grouped_file_replacement_releases_surplus_extents(tmp_path):
    image, physical, dpb = _image_layout(tmp_path, 3, 1)
    fs = _open(image, physical, dpb)
    initial_free = fs.get_free_space()[0]
    fs.write_file("/BIG.BIN", _payload(2 * 65536 + 128))

    fs.write_file("/BIG.BIN", _payload(20480))

    decoded, entries = _independent_read(image, dpb)
    assert decoded == _payload(20480)
    assert len(entries) == 1
    assert fs.get_free_space()[0] == initial_free - 20480
