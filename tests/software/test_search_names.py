"""Filename matching uses display names and preserves unique operation paths."""

import pytest

from fatfloppy.core.ownership import Entry
from fatfloppy.core.search import RESULT_LIMIT, search_names


def test_filename_search_respects_users_and_opaque_names():
    files = [
        Entry("/U0:FILE.COM", "FILE.COM", "/"),
        Entry("/U7:FILE.COM", "FILE.COM", "/"),
        Entry("/opaque", "prefix/abc.prg", "/PART"),
        Entry("/SUB", "SUB", "/", True),
    ]
    assert [m.entry for m in search_names(files, "f?le.*").matches] == files[:2]
    assert search_names(files, "/ABC").matches[0].entry == files[2]
    assert len(search_names(files, "*").matches) == 3
    assert len(search_names(files, "ile.").matches) == 2
    assert not search_names(files, "f?le.*", match_case=True).matches
    assert not search_names(files, "U7:").matches
    with pytest.raises(ValueError):
        search_names(files, "")


def test_search_reports_truncation_only_when_needed():
    files = [Entry(f"/{i}", str(i), "/") for i in range(RESULT_LIMIT + 1)]
    assert not search_names(files[:-1], "*").limited
    report = search_names(files, "*")
    assert report.limited and len(report.matches) == RESULT_LIMIT


def test_cp_m_results_distinguish_same_name_without_exposing_opaque_paths():
    entries = [
        Entry("/U0:FILE.COM", "FILE.COM", "/"),
        Entry("/U7:FILE.COM", "FILE.COM", "/"),
        Entry("/opaque:address", "FILE.COM", "/PART"),
    ]
    matches = search_names(entries, "file.com").matches
    assert [m.entry.display_path for m in matches] == [
        "/U0/FILE.COM",
        "/U7/FILE.COM",
        "/PART/FILE.COM",
    ]
