"""FAT byte ownership follows directory identity and the actual FAT12 links."""

import struct

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.ownership import FileSpan

from .test_87_fat_allocation_ownership import RawFAT


@pytest.fixture
def volume(tmp_path):
    controller = DiskController()
    image = tmp_path / "spans.img"
    try:
        assert controller.format_disk_media("ibm_3.5_720k", file_path=str(image))
        yield controller, image
    finally:
        controller.close_disk()


def test_fragmented_fat_file_and_nested_directory(volume):
    c, image = volume
    assert c.create_directory("/DOCS")
    assert c.write_file("/GAP", bytes(1024))
    assert c.write_file("/NOTE.BIN", b"other")
    assert c.delete_item("/GAP")
    payload = b"A" * 512 + b"B" * 512 + bytes(range(17))
    assert c.write_file("/DOCS/NOTE.BIN", payload)
    c.flush()
    before = image.read_bytes()
    raw = RawFAT(before)
    # An independently decoded BPB and directory locate the two extents.
    folder = raw.starting_cluster(raw.entry("DOCS"))
    start = raw.starting_cluster(raw.entry("NOTE.BIN", folder))
    offset = raw.fat + start * 3 // 2
    packed = struct.unpack_from("<H", before, offset)[0]
    tail = packed >> 4 if start & 1 else packed & 0xFFF
    assert tail != start + 1
    a, b = (raw.cluster_offset(cluster) // 512 for cluster in (start, tail))
    fs = c.filesystem
    spans = list(fs.iter_file_spans("/DOCS/NOTE.BIN"))
    assert spans == [
        FileSpan(a, 0, 512, 0),
        FileSpan(a + 1, 0, 512, 512),
        FileSpan(b, 0, 17, 1024),
        FileSpan(b, 17, 495, None, "slack"),
        FileSpan(b + 1, 0, 512, None, "slack"),
    ]
    recovered = b"".join(
        c.disk.inspect_sector(span.lba).data[: span.length]
        for span in spans
        if span.role == "data"
    )
    assert recovered == c.read_stored_file("/DOCS/NOTE.BIN") == payload
    other = next(fs.iter_file_spans("/NOTE.BIN"))
    assert other.lba not in {span.lba for span in spans}
    for path, start_byte, length in (
        ("/", raw.root, raw.root_size),
        ("/DOCS", raw.cluster_offset(folder), raw.cluster_size),
    ):
        assert list(fs.iter_file_spans(path)) == [
            FileSpan(i // 512, 0, 512, None, "directory")
            for i in range(start_byte, start_byte + length, 512)
        ]
    assert image.read_bytes() == before


@pytest.mark.parametrize("loop", [False, True])
def test_fat_short_chain_exposes_only_the_recovered_prefix(volume, loop):
    c, image = volume
    assert c.write_file("/CUT", b"A" * 1024 + b"unreachable")
    c.close_disk()
    raw = RawFAT(bytearray(image.read_bytes()))
    first = raw.starting_cluster(raw.entry("CUT"))
    raw.set_fat(first, first if loop else 0xFFF)
    image.write_bytes(raw.data)
    assert c.open_disk(str(image))
    assert c.filesystem.read_file_with_status("/CUT") == (b"A" * 1024, True)
    lba = raw.cluster_offset(first) // 512
    assert list(c.filesystem.iter_file_spans("/CUT")) == [
        FileSpan(lba, 0, 512, 0),
        FileSpan(lba + 1, 0, 512, 512),
    ]


def test_zero_length_file_with_allocated_clusters_has_only_slack(volume):
    c, image = volume
    assert c.write_file("/EMPTY", b"")
    assert c.write_file("/TAIL", b"retained")
    c.close_disk()
    raw = RawFAT(bytearray(image.read_bytes()))
    entry = raw.entry("TAIL")
    struct.pack_into("<I", raw.data, entry + 28, 0)
    lba = raw.cluster_offset(raw.starting_cluster(entry)) // 512
    image.write_bytes(raw.data)
    assert c.open_disk(str(image))
    assert list(c.filesystem.iter_file_spans("/EMPTY")) == []
    assert list(c.filesystem.iter_file_spans("/TAIL")) == [
        FileSpan(lba, 0, 512, None, "slack"),
        FileSpan(lba + 1, 0, 512, None, "slack"),
    ]
