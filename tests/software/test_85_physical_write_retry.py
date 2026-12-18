"""A retry must restore the original full intention, not accept damaged media."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fatfloppy.core.drivers import greaseweazle as gw

from .physical_backend import decoded_track, make_driver


@pytest.mark.parametrize("failure", ["verify", "write_exception", "read_exception"])
@pytest.mark.parametrize("edit_before_retry", [False, True])
def test_retry_preserves_every_intended_sector(monkeypatch, failure, edit_before_retry):
    driver = make_driver(monkeypatch)
    media = {1: b"A" * 128, 2: b"B" * 128}
    original = dict(media)
    attempts = []
    reads = []

    # This boundary exposes the actual complete data passed to the encoder.
    monkeypatch.setattr(
        driver, "_convert_to_flux", lambda c, h: dict(driver.track_data[(c, h)])
    )

    def write_track(**kwargs):
        attempts.append(dict(kwargs["flux_list"]))
        media.update(kwargs["flux_list"])
        if len(attempts) == 1:
            media[2] = b"Z" * 128
            if failure == "write_exception":
                raise OSError("write interrupted after media changed")

    def read_track(*_args):
        reads.append(dict(media))
        if failure == "read_exception" and len(reads) == 3:
            raise OSError("verification read failed")
        return None, SimpleNamespace(track=decoded_track(driver, media))

    driver.usb.write_track.side_effect = write_track
    monkeypatch.setattr(gw.read, "read_with_retry", Mock(side_effect=read_track))
    driver.write_sector(0, 0, 0, b"X" * 128)
    with pytest.raises(OSError):
        driver.flush()
    assert driver.dirty
    assert attempts == [{1: b"X" * 128, 2: original[2]}]
    assert media[2] != original[2]

    # Failed verification may replace decoded caches. The known B bytes must
    # survive even if a caller clears those caches before retrying.
    driver.track_data.clear()
    driver.sector_cache.clear()
    if edit_before_retry:
        driver.write_sector(0, 0, 0, b"Y" * 128)
    expected = {1: (b"Y" if edit_before_retry else b"X") * 128, 2: original[2]}
    driver.flush()

    assert attempts[1] == expected
    assert media == expected
    assert not driver.dirty
    assert driver.dirty_sectors == {}
    assert driver.read_sector(0, 0, 1) == original[2]


def test_preread_failure_retains_only_known_caller_bytes(monkeypatch):
    driver = make_driver(monkeypatch)
    monkeypatch.setattr(gw.read, "read_with_retry", Mock(return_value=(None, None)))
    driver.write_sector(0, 0, 0, b"X" * 128)
    with pytest.raises(OSError):
        driver.flush()
    assert driver.dirty_sectors[(0, 0)] == {1: b"X" * 128}
    driver.usb.write_track.assert_not_called()
