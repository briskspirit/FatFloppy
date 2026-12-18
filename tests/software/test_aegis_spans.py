"""Map AEGIS file content, excluding sparse pages and managed headers."""

from pathlib import Path

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.apollo_floppy import ApolloFloppyDriver
from fatfloppy.core.filesystems.apollo_aegis_fs import ApolloAegisFilesystem
from fatfloppy.core.ownership import FileSpan

from .test_53_aegis_parser import AegisVolumeBuilder, _storage_header


def _open(path):
    driver = ApolloFloppyDriver(str(path))
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    return ApolloAegisFilesystem(disk)


def _check_ranges(fs, path):
    content = fs.read_file(path)
    spans = list(fs.iter_file_spans(path))
    assert sorted({span.lba for span in spans}) == fs.get_file_allocation_units(path)
    rebuilt = bytearray(len(content))
    last = 0
    for span in spans:
        assert 0 <= span.sector_offset < span.sector_offset + span.length <= 1024
        if span.role != "data":
            assert span.file_offset is None
            continue
        assert last <= span.file_offset
        last = span.file_offset + span.length
        assert last <= len(content)
        data = fs.disk.inspect_sector(span.lba).data
        rebuilt[span.file_offset : last] = data[
            span.sector_offset : span.sector_offset + span.length
        ]
    assert bytes(rebuilt) == content
    return spans


@pytest.mark.parametrize(
    "path", ["/SYSBOOT", "/sys/dm/dm", "/SYS/SPM/STARTUP_TEMPLATES/STARTUP.SPM"]
)
def test_real_aegis_pages_reconstruct_catalog_reads(path):
    fs = _open(Path(__file__).parents[1] / "resources/APOLLO/disk5.img")
    spans = _check_ranges(fs, path)
    if path == "/SYSBOOT":
        assert spans == [FileSpan(2 + i, 0, 1024, i * 1024) for i in range(10)]
    if path == "/sys/dm/dm":
        assert 735 not in {span.lba for span in spans}  # L1 index page


def test_header_sparse_and_tail_bytes_keep_logical_offsets(tmp_path):
    image = tmp_path / "sparse.img"
    managed = _storage_header(2059) + b"A" * 992 + bytes(1024) + b"B" * 11
    image.write_bytes(
        AegisVolumeBuilder()
        .with_file("note", content=managed, type_uid_hi=0x311, sparse_pages=(1,))
        .with_file("raw", content=managed, type_uid_hi=0x302)
        .with_file("empty", size=0)
        .build()
    )
    fs = _open(image)
    first, last = fs.get_file_allocation_units("/note")
    assert _check_ranges(fs, "/note") == [
        FileSpan(first, 0, 32, None, "header"),
        FileSpan(first, 32, 992, 0),
        FileSpan(last, 0, 11, 2016),
        FileSpan(last, 11, 1013, None, "slack"),
    ]
    assert _check_ranges(fs, "/raw")[0].sector_offset == 0
    for path in ("/", "/empty", "/absent"):
        assert list(fs.iter_file_spans(path)) == []


def test_sparse_indirect_pages_reconstruct_without_densifying_offsets(tmp_path):
    path = tmp_path / "large.img"
    path.write_bytes(
        AegisVolumeBuilder()
        .with_file("large", size=350_000, sparse_pages=(0, 32, 288))
        .build()
    )
    data = [s for s in _check_ranges(_open(path), "/large") if s.role == "data"]
    assert [s.file_offset for s in data] == [
        i * 1024 for i in range(342) if i not in (0, 32, 288)
    ]
