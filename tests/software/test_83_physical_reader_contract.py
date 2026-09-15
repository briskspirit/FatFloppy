"""Exercise the installed reader contract without replacing read_with_retry."""

from unittest.mock import Mock

import pytest

from fatfloppy.core.drivers import greaseweazle as gw

from .physical_backend import decoded_track, make_driver


def test_real_reader_decodes_simulated_flux(monkeypatch):
    driver = make_driver(monkeypatch)
    payloads = {1: b"A" * 128, 2: bytes(128)}
    flux = decoded_track(driver, payloads).master_track().flux()
    driver.usb.read_track.return_value = flux

    assert driver.read_sector(0, 0, 0) == payloads[1]
    assert driver.read_sector(0, 0, 1) == payloads[2]
    assert driver.usb.read_track.call_count == 1
    gw.util.usb_open.assert_not_called()


@pytest.mark.parametrize(
    "error", [OSError("USB read failed"), AttributeError("API changed")]
)
def test_reader_failure_is_explicit_and_retryable(monkeypatch, error):
    driver = make_driver(monkeypatch)
    driver.usb.read_track.side_effect = error

    with pytest.raises(OSError, match="sector"):
        driver.read_sector(0, 0, 0)
    assert not driver.sector_cache

    driver.usb.read_track.side_effect = None
    driver.usb.read_track.return_value = (
        decoded_track(driver, {1: b"R" * 128, 2: b"S" * 128}).master_track().flux()
    )
    assert driver.read_sector(0, 0, 0) == b"R" * 128


def test_unrecovered_track_is_not_fabricated_as_zero_bytes(monkeypatch):
    driver = make_driver(monkeypatch)
    monkeypatch.setattr(gw.read, "read_with_retry", Mock(return_value=(None, None)))

    with pytest.raises(OSError, match="sector"):
        driver.read_sector(0, 0, 0)
    assert not driver.sector_cache
