"""Search across logical boundaries while keeping exact byte addresses."""

from unittest.mock import Mock

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.base_driver import DiskIODriver
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat
from fatfloppy.core.search import MatchPart, search_disk
from fatfloppy.core.search_pattern import compile_pattern
from fatfloppy.core.sectors import SectorMetadata


def media(payloads, flags=None):
    driver = Mock(spec=DiskIODriver)
    tracks = [
        TrackFormat(i, i, 0, 0, 1, "FM", 250, bytes_per_sector=len(row))
        for i, row in enumerate(payloads)
        if row is not None
    ]
    driver.get_recorded_sector_size.return_value = None
    driver.read_sector.side_effect = lambda c, _h, _s: payloads[c]
    driver.describe_sector.side_effect = lambda c, _h, _s: SectorMetadata(
        flags=frozenset((flags or {}).get(c, ()))
    )
    disk = Disk(driver)
    disk.set_geometry(PhysicalFormat(len(payloads), 1, 300, False, 128, tracks))
    return disk


def test_mixed_size_multisector_hit_retains_precise_addresses():
    disk = media([b"aAB", b"C", b"DEFF"], {1: {"damaged"}})
    report = search_disk(disk, compile_pattern("41 ?? 43 44 45", "Hex"))
    (hit,) = report.matches
    assert hit.parts == (
        MatchPart(0, 1, 2),
        MatchPart(1, 0, 1, True),
        MatchPart(2, 0, 2),
    )
    assert hit.file_offset is None and hit.preview == b"ABCDE"
    assert disk.driver.read_sector.call_count == 3


def test_overlapping_matches_across_sector_edges_once_each():
    disk = media([b"xAA", b"A", b"AA"])
    hits = search_disk(disk, compile_pattern("AAA")).matches
    assert [(m.parts[0].lba, m.parts[0].offset) for m in hits] == [
        (0, 1),
        (0, 2),
        (1, 0),
    ]
    assert len(search_disk(disk, compile_pattern("A")).matches) == 5


@pytest.mark.parametrize("hole", [None, "missing", "truncated", "unreadable"])
def test_unreadable_sectors_and_unformatted_tracks_break_the_stream(hole):
    disk = media([b"AB", None if hole is None else bytes(2), b"CD"], {1: {hole}})
    for pattern in ("42 43", "00", "42 00 00 43"):
        report = search_disk(disk, compile_pattern(pattern, "Hex"))
        assert not report.matches and report.unavailable + report.gaps == 1
    assert search_disk(disk, compile_pattern("CD")).matches


def test_stops_after_result_limit_or_cancel_and_propagates_progress():
    disk = media([bytes(1024)] * 10)
    progress = Mock()
    report = search_disk(disk, compile_pattern("00", "Hex"), progress_callback=progress)
    assert report.limited and disk.driver.read_sector.call_count == 1
    assert progress.called
    disk.driver.read_sector.reset_mock()
    assert not search_disk(
        disk, compile_pattern("xx"), is_cancelled=lambda: True
    ).matches
    disk.driver.read_sector.assert_not_called()


def test_result_budget_also_limits_parts_on_tiny_variable_records(monkeypatch):
    monkeypatch.setattr("fatfloppy.core.search.PART_LIMIT", 9)
    disk = media([b"X"] * 12)
    report = search_disk(disk, compile_pattern("XXXX"))
    assert report.limited and len(report.matches) == 2
    assert all(len(m.parts) == 4 for m in report.matches)


@pytest.mark.parametrize("rows", [[None, b"AB"], [b"AB", None, None]])
def test_unformatted_prefix_and_suffix_are_both_reported(rows):
    assert search_disk(media(rows), compile_pattern("A")).gaps == 1
