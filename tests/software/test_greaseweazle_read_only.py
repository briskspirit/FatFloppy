"""The driver's lock also protects callers that bypass the controller."""

import pytest

from .physical_backend import make_driver


def test_read_only_driver_rejects_writes_before_buffering(monkeypatch):
    driver = make_driver(monkeypatch)
    driver.read_only = True
    driver.set_physical_format(driver.physical_format)
    with pytest.raises(PermissionError, match="read-only"):
        driver.write_sector(0, 0, 0, b"A" * 128)
    driver.flush()
    assert not driver.dirty
    driver.usb.read_track.assert_not_called()
    driver.usb.write_track.assert_not_called()


def test_locking_pending_changes_prevents_flush(monkeypatch):
    driver = make_driver(monkeypatch)
    driver.write_sector(0, 0, 0, b"A" * 128)
    driver.read_only = True
    with pytest.raises(PermissionError, match="read-only"):
        driver.flush()
    assert driver.read_sector(0, 0, 0) == b"A" * 128
    assert driver.dirty
    driver.usb.read_track.assert_not_called()
    driver.usb.write_track.assert_not_called()
