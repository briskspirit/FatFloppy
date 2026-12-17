"""A single unencodable track must leave the prior IMD intact."""

from copy import deepcopy
from dataclasses import replace

import pytest

from fatfloppy.core.drivers.imd import IMDImageDriver
from fatfloppy.core.filesystem_registry import FilesystemRegistry


@pytest.mark.parametrize("invalid", ["rate", "size", "duplicate", "missing", "overlap"])
def test_refuse_unsupported_track_before_mutation(tmp_path, invalid):
    path = tmp_path / "old.imd"
    profile = FilesystemRegistry.get_all_formats()["ibm_3.5_720k"]
    driver = IMDImageDriver(str(path))
    driver.format_imd(profile)
    driver.flush()
    original = path.read_bytes()

    bad = deepcopy(profile)
    first = bad.physical_format.track_formats[0]
    first.track_end = 78
    last = replace(first, track_start=79, track_end=79)
    if invalid != "missing":
        bad.physical_format.track_formats.append(last)
    if invalid == "rate":
        last.rate = 1000
    elif invalid == "size":
        last.bytes_per_sector = 137
    elif invalid == "duplicate":
        last.sector_translation_table = [1] * 9
    elif invalid == "overlap":
        last.track_start = 78

    with pytest.raises(ValueError, match="IMD cannot represent"):
        driver.format_imd(bad)
    assert driver.physical_format == profile.physical_format
    assert not driver.dirty
    driver.flush()
    assert path.read_bytes() == original
