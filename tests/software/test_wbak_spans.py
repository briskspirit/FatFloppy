"""Translate primary WBAK DATA extents without indexing frames or lost bytes."""

from pathlib import Path

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.apollo_floppy import ApolloFloppyDriver
from fatfloppy.core.filesystems.apollo_wbak_fs import ApolloWbakFilesystem
from fatfloppy.core.ownership import FileSpan

from .test_49_apollo_wbak_parser import build_two_volume_set
from .test_51_apollo_fs import build_nameless_image

RESOURCES = Path(__file__).parents[1] / "resources/APOLLO"


def _open(path):
    driver = ApolloFloppyDriver(str(path))
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    return ApolloWbakFilesystem(disk)


def _check_ranges(fs, path, expected_gaps=()):
    spans = list(fs.iter_file_spans(path))
    assert sorted({s.lba for s in spans}) == fs.get_file_allocation_units(path)
    content = fs.read_file(path)
    rebuilt = bytearray(len(content))
    gaps = []
    end = 0
    for span in spans:
        assert 0 <= span.sector_offset < span.sector_offset + span.length <= 1024
        if span.role != "data":
            assert span.file_offset is None
            continue
        assert end <= span.file_offset
        if end < span.file_offset:
            gaps.append((end, span.file_offset))
        end = span.file_offset + span.length
        assert end <= len(content)
        data = fs.disk.inspect_sector(span.lba).data
        rebuilt[span.file_offset : end] = data[
            span.sector_offset : span.sector_offset + span.length
        ]
    if end < len(content):
        gaps.append((end, len(content)))
    assert tuple(gaps) == expected_gaps
    assert bytes(rebuilt) == content
    return spans


def test_declared_eof_can_fall_in_the_middle_of_a_tape_segment():
    fs = _open(RESOURCES / "disk8.img")
    assert _check_ranges(fs, "/INSTALL/com/cleanup_v1.0") == [
        FileSpan(39, 714, 32, None, "header"),
        FileSpan(39, 746, 272, 0),
        FileSpan(40, 6, 922, 272),
        FileSpan(40, 928, 90, None, "slack"),
        FileSpan(41, 6, 732, None, "slack"),
    ]
    _check_ranges(fs, "/install/com/srf")  # first of two identical catalog paths


@pytest.mark.parametrize(
    "disk,path,gap",
    [
        (8, "/com/ftn_sr9.2", (128214, 129226)),  # lost tape segment
        (8, "/install/com/cpt", (2316, 5460)),  # chunk cut at a block end
        (2, "/sys5/etc/fix_cache~1", (1430, 2344)),  # recovered name, missing tail
    ],
)
def test_holes_have_no_owner_and_do_not_shift_later_file_bytes(disk, path, gap):
    fs = _open(RESOURCES / f"disk{disk}.img")
    _check_ranges(fs, path, (gap,))


def test_volume_attachment_never_claims_other_media(tmp_path):
    backup = build_two_volume_set()
    image = tmp_path / "primary.img"
    image.write_bytes(backup.vol_a)
    fs = _open(image)
    before = _check_ranges(fs, "/com/bigfile")
    assert sum(s.length for s in before if s.role == "data") == len(backup.prefix)
    fs.attach_volume(backup.vol_b)
    assert fs.read_file("/com/bigfile") == backup.content
    assert list(fs.iter_file_spans("/com/bigfile")) == before
    assert fs.read_file("/com/followon") == backup.follow_content
    assert not list(fs.iter_file_spans("/com/followon"))


def test_primary_entries_sharing_a_sector_keep_distinct_operation_paths(tmp_path):
    image = tmp_path / "names.img"
    image.write_bytes(build_nameless_image())
    fs = _open(image)
    first = _check_ranges(fs, "/treeq/?")
    second = _check_ranges(fs, "/treeq/?~1")
    assert first[-1].lba == second[-1].lba
    assert first[-1].sector_offset + first[-1].length <= second[0].sector_offset
    for path in ("/treeq", "/absent"):
        assert not list(fs.iter_file_spans(path))
    assert not list(_open(RESOURCES / "disk2.img").iter_file_spans("/sys5/etc/rc"))
