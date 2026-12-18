"""Stored-byte search follows logical order, clips EOF and never fills holes."""

from types import SimpleNamespace

from fatfloppy.core.ownership import Entry, FileSpan, OwnershipIndex
from fatfloppy.core.search import MatchPart, search_contents, search_disk
from fatfloppy.core.search_pattern import compile_pattern

from .test_disk_search import media


def test_fragmented_file_skips_sector_links_and_eof_slack():
    disk = media([b"01CD..", b"02EF..", b"03AB..", b"04XY.."])
    files = [Entry("/id", "file", "/"), Entry("/id2", "other", "/")]

    def spans(path):
        for offset, lba in enumerate([2, 0, 1] if path == "/id" else [3]):
            yield FileSpan(lba, 0, 2, None, "link")
            yield FileSpan(lba, 2, 2, offset * 2)
            yield FileSpan(lba, 4, 2, None, "slack")

    index = OwnershipIndex(SimpleNamespace(disk=disk, iter_file_spans=spans), files)
    pattern = compile_pattern("bcde", match_case=False)
    assert not search_disk(disk, pattern).matches
    (hit,) = search_contents(disk, index, pattern).matches
    assert hit.entry == files[0] and hit.file_offset == 1 and hit.preview == b"BCDE"
    assert hit.parts == (MatchPart(2, 3, 1), MatchPart(0, 2, 2), MatchPart(1, 2, 1))
    for needle in ("..", "03", "FX"):
        assert not search_contents(disk, index, compile_pattern(needle)).matches
    assert len(search_disk(disk, compile_pattern("..")).matches) == 4


def test_gaps_unreadable_sectors_and_incomplete_files_are_reported():
    disk = media([b"AB", b"CD", b"EF", b"GH"], {2: {"missing"}})

    def spans(path):
        if path == "/incomplete":
            raise OSError("bad chain")
        for i in range(4):
            yield FileSpan(i, 0, 2, i * 2 + (3 if i else 0))

    index = OwnershipIndex(
        SimpleNamespace(disk=disk, iter_file_spans=spans),
        [Entry("/a", "a", "/"), Entry("/incomplete", "incomplete", "/")],
    )
    for needle in ("BC", "DG", "DEF"):
        report = search_contents(disk, index, compile_pattern(needle))
        assert not report.matches
        assert report.gaps == report.unavailable == report.skipped_files == 1
    (hit,) = search_contents(disk, index, compile_pattern("G")).matches
    assert hit.file_offset == 9
