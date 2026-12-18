"""The reverse index keeps exact byte ranges, identities and partial failures."""

from types import SimpleNamespace

import pytest

from fatfloppy.core.ownership import Entry, FileSpan, OwnershipIndex


def test_shared_sector_keeps_distinct_paths_and_roles():
    entries = [
        Entry("/opaque-1", "SAME", "/"),
        Entry("/opaque-2", "SAME", "/"),
        Entry("/broken", "BAD", "/SUB"),
    ]

    def spans(path):
        yield FileSpan(4, 0, 2, None, "link")
        yield FileSpan(4, 2, 126, 0)
        if path == "/broken":
            yield FileSpan(5, 1, 128, 126)

    fs = SimpleNamespace(
        iter_file_spans=spans,
        disk=SimpleNamespace(sector_info=lambda _lba: SimpleNamespace(size=128)),
    )
    index = OwnershipIndex(fs, entries)
    assert len(index.owners(4)) == 4
    assert {entry.path for entry, span in index.owners(4) if span.role == "data"} == {
        "/opaque-1",
        "/opaque-2",
    }
    assert index.owners(5) == () and index.spans_for("/broken") == ()
    assert index.spans_for("/opaque-1")[0].role == "link"
    assert "sector 5" in index.errors["/broken"]
    assert entries[-1].display_path == "/SUB/BAD"


@pytest.mark.parametrize(
    "values", [(-1, 0, 1, 0), (0, -1, 1, 0), (0, 0, 0, 0), (0, 0, 1, -1)]
)
def test_invalid_ranges(values):
    with pytest.raises(ValueError):
        FileSpan(*values)
