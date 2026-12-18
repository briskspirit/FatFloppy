"""Unrecovered codec placeholders must never become preserved disk contents."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fatfloppy.core.drivers import greaseweazle as gw

from .physical_backend import decoded_track, make_driver


@pytest.mark.parametrize("marker", ["sector", "idam", "dam", "unknown"])
def test_bad_crc_is_not_returned_or_cached_as_data(monkeypatch, marker):
    driver = make_driver(monkeypatch)
    track = decoded_track(driver, {1: b"A" * 128, 2: b"B" * 128})
    bad = track.sectors[1]
    if marker in ("sector", "unknown"):
        bad.crc = 0xFFFF if marker == "sector" else None
    else:
        getattr(bad, marker).crc = 0xFFFF
    monkeypatch.setattr(gw.read, "read_with_retry", Mock(return_value=(None, track)))

    assert driver.read_sector(0, 0, 0) == b"A" * 128
    with pytest.raises(OSError, match="sector"):
        driver.read_sector(0, 0, 1)
    assert (0, 0, 1) not in driver.sector_cache
    assert 2 not in driver.track_data[(0, 0)]


def test_partial_write_refuses_unrecovered_untouched_sector(monkeypatch):
    driver = make_driver(monkeypatch)
    partial = decoded_track(driver, {1: b"A" * 128})
    assert partial.nr_missing() == 1
    assert partial.sectors[1].dam.crc == 0xFFFF
    monkeypatch.setattr(
        gw.read,
        "read_with_retry",
        Mock(return_value=(None, SimpleNamespace(track=partial))),
    )
    driver.write_sector(0, 0, 0, b"X" * 128)

    with pytest.raises(OSError):
        driver.flush()
    driver.usb.write_track.assert_not_called()
    assert driver.dirty
    assert driver.read_sector(0, 0, 0) == b"X" * 128


def test_verification_rejects_matching_bytes_with_bad_crc(monkeypatch):
    driver = make_driver(monkeypatch)
    payloads = {1: b"A" * 128, 2: b"B" * 128}
    readback = decoded_track(driver, payloads)
    readback.sectors[1].dam.crc = 0xFFFF
    monkeypatch.setattr(
        gw.read,
        "read_with_retry",
        Mock(return_value=(None, SimpleNamespace(track=readback))),
    )

    with pytest.raises(OSError, match="verify"):
        driver._verify_track(0, 0, payloads)


def test_partial_scan_cannot_shrink_geometry_to_only_recovered_sectors(monkeypatch):
    driver = make_driver(monkeypatch)
    partial = decoded_track(driver, {1: b"A" * 128})
    scan = SimpleNamespace(track=partial)
    monkeypatch.setattr(gw.read, "read_with_retry", Mock(return_value=(None, scan)))

    # A successful scan with only one valid ID would establish a one-sector
    # geometry, allowing a later full-track write to erase the unread second ID.
    result = driver._read_track_with_format(0, 0, (gw.FORMAT_IBM_SCAN, None))
    assert result is None
    assert driver.physical_format.get_sectors_per_track(0, 0) == 2
    driver.usb.write_track.assert_not_called()


@pytest.mark.parametrize("rewrite_all", [False, True])
def test_caller_can_replace_unread_sector_without_losing_recovered_data(
    monkeypatch, rewrite_all
):
    driver = make_driver(monkeypatch)
    intended = {1: b"X" * 128, 2: b"B" * 128}
    partial = decoded_track(driver, {2: intended[2]})
    # The address and mark must still be observable for a sector whose
    # unreadable payload is being replaced, including full-track edits.
    partial.sectors[0].idam.crc = 0
    good = decoded_track(driver, intended)
    reader = Mock(
        side_effect=[(None, SimpleNamespace(track=t)) for t in (partial, partial, good)]
    )
    monkeypatch.setattr(gw.read, "read_with_retry", reader)
    driver.write_sector(0, 0, 0, intended[1])
    if rewrite_all:
        driver.write_sector(0, 0, 1, intended[2])

    driver.flush()
    assert not driver.dirty
    assert driver.track_data[(0, 0)] == intended
    driver.usb.write_track.assert_called_once()
    assert reader.call_count == 3
