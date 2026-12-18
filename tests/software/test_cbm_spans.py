"""CBM ownership distinguishes links, payload, slack and REL control bytes."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.ownership import Entry, FileSpan, OwnershipIndex
from fatfloppy.core.search import search_contents, search_disk
from fatfloppy.core.search_pattern import BytePattern

from .test_42_cbm_filesystem_read import d64_with_file, formatted_d81_bytes, open_fs


def reconstruct(fs, spans):
    result = bytearray()
    for span in spans:
        if span.role != "data":
            assert span.file_offset is None
            continue
        assert span.file_offset == len(result)
        data = fs.disk.inspect_sector(span.lba).data
        start = span.sector_offset
        result.extend(data[start : start + span.length])
    return bytes(result)


def test_d64_fragmented_track_sector_chain():
    payload = b"A" * 254 + b"B" * 22
    fs = open_fs(d64_with_file(payload))
    path = fs.list_directory("/")[0].path
    spans = list(fs.iter_file_spans(path))
    # D64 track 17 starts at 16 * 21. The next block is at sector 10.
    first = 16 * 21
    assert spans == [
        FileSpan(first, 0, 2, None, "link"),
        FileSpan(first, 2, 254, 0),
        FileSpan(first + 10, 0, 2, None, "link"),
        FileSpan(first + 10, 2, 22, 254),
        FileSpan(first + 10, 24, 232, None, "slack"),
    ]
    assert reconstruct(fs, spans) == fs.read_file(path) == payload


@pytest.mark.parametrize(
    "link", [bytes((17, 0)), bytes((99, 2)), bytes((0, 0)), bytes((0, 1))]
)
def test_partial_chains_keep_last_recovered_bytes_once(link):
    raw = d64_with_file(b"A" * 254 + b"unreachable")
    first = 16 * 21
    raw[first * 256 : first * 256 + 2] = link
    fs = open_fs(raw)
    path = fs.list_directory("/")[0].path
    spans = list(fs.iter_file_spans(path))
    last = (
        FileSpan(first, 2, 254, 0)
        if link[0]
        else FileSpan(first, 2, 254, None, "slack")
    )
    assert spans == [FileSpan(first, 0, 2, None, "link"), last]
    expected = b"A" * 254 if link[0] else b""
    assert fs.read_file_with_status(path) == (expected, link != bytes((0, 1)))
    assert reconstruct(fs, spans) == expected


def test_d81_raw_partition_contains_all_bytes_across_track_boundary():
    raw = formatted_d81_bytes()
    entry = (39 * 40 + 3) * 256
    raw[entry + 2 : entry + 5] = bytes([0x85, 1, 39])
    raw[entry + 5 : entry + 21] = b"RAW".ljust(16, b"\xa0")
    raw[entry + 30] = 2
    payload = bytes(range(256)) * 2
    raw[39 * 256 : 41 * 256] = payload
    fs = open_fs(raw)
    path = fs.list_directory("/")[0].path
    spans = list(fs.iter_file_spans(path))
    assert spans == [FileSpan(39, 0, 256, 0), FileSpan(40, 0, 256, 256)]
    assert reconstruct(fs, spans) == fs.read_file(path) == payload


@pytest.fixture
def controller():
    c = DiskController()
    yield c
    c.close_disk()


def test_root_slash_name_and_partition_child_keep_separate_identity(
    controller, tmp_path
):
    c = controller
    image = tmp_path / "shadow.d81"
    assert c.format_disk_media("cbm_1581_d81", file_path=str(image), disk_type="CBM")
    assert c.write_file("/A/B", b"literal name")
    assert c.create_directory("/A")
    assert c.write_file("/A/B", b"inside partition")
    raw = image.read_bytes()
    fs = c.filesystem
    root, folder = fs.list_directory("/")
    child = fs.list_directory("/A")[0]
    assert root.name == "A/B" and child.name == "B"
    assert folder.is_dir and root.path != child.path
    owners = []
    for item, expected in ((root, b"literal name"), (child, b"inside partition")):
        spans = list(fs.iter_file_spans(item.path))
        assert reconstruct(fs, spans) == c.read_stored_file(item.path) == expected
        owners.append(spans[0].lba)
    assert owners[0] != owners[1]
    root_dir = 39 * 40 + 3
    partition_track = raw[root_dir * 256 + 32 + 3]
    sub_dir = (partition_track - 1) * 40 + 3
    for path, lba in (("/", root_dir), ("/A", sub_dir)):
        assert list(fs.iter_file_spans(path)) == [
            FileSpan(lba, 0, 2, None, "link"),
            FileSpan(lba, 2, 254, None, "directory"),
        ]
    assert image.read_bytes() == raw


@pytest.mark.parametrize(
    "profile,expected_control", [("cbm_1541_d64", 2), ("cbm_1581_d81", 3)]
)
def test_rel_side_sectors_are_separate_from_stored_records(
    controller, tmp_path, profile, expected_control
):
    image = tmp_path / ("records." + profile[-3:])
    assert controller.format_disk_media(profile, file_path=str(image), disk_type="CBM")
    payload = b"R" * (254 * 120 + 1)
    assert controller.write_file("/DATA,r:127", payload)
    fs = controller.filesystem
    item = fs.list_directory("/")[0]
    spans = list(fs.iter_file_spans(item.path))
    assert reconstruct(fs, spans) == fs.read_file(item.path) == payload + bytes(126)
    controls = [span for span in spans if span.role == "control"]
    assert len(controls) == expected_control
    data = {span.lba for span in spans if span.role == "data"}
    assert len(data) == 121
    for span in controls:
        assert span.lba not in data
        assert FileSpan(span.lba, 0, 2, None, "link") in spans
    assert len(data) + len(controls) == item.extra_data["sectors"]
    mapped_data, mapped_controls = controller.get_file_map_units(item.path)
    assert set(mapped_data) == data
    assert mapped_controls == [span.lba for span in controls]
    # Index bytes remain visible only to a raw disk search.
    pattern = BytePattern(fs.disk.inspect_sector(mapped_controls[0]).data[2:20])
    index = OwnershipIndex(fs, [Entry(item.path, item.name, "/", size=item.size)])
    assert not index.errors
    assert not search_contents(fs.disk, index, pattern).matches
    assert any(
        hit.parts[0].lba == mapped_controls[0]
        for hit in search_disk(fs.disk, pattern).matches
    )


def test_invalid_rel_side_pointer_does_not_hide_readable_data():
    raw = d64_with_file(b"records")
    entry = (17 * 21 + 1) * 256
    raw[entry + 2] = 0x84
    raw[entry + 21 : entry + 24] = bytes([99, 2, 7])
    fs = open_fs(raw)
    path = fs.list_directory("/")[0].path
    spans = list(fs.iter_file_spans(path))
    assert all(s.role != "control" for s in spans)
    assert fs.get_file_map_units(path) == ([16 * 21], [])
    assert reconstruct(fs, spans) == fs.read_file(path) == b"records"
