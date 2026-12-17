"""Probe failures are shared within one detection pass and retryable after it."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from fatfloppy.core.drivers import greaseweazle as gw

from .physical_backend import decoded_track, make_driver


def test_partial_track_probed_once_per_layout(monkeypatch):
    driver = make_driver(monkeypatch)
    partial = decoded_track(driver, {1: b"A" * 128})
    reader = Mock(return_value=(None, partial))
    monkeypatch.setattr(gw.read, "read_with_retry", reader)
    with driver.probing():
        for _ in range(50):
            driver.set_physical_format(driver.physical_format)
            assert driver.read_sector(0, 0, 0) == b"A" * 128
            with pytest.raises(OSError):
                driver.read_sector(0, 0, 1)
        assert reader.call_count == 1
        changed = deepcopy(driver.physical_format)
        changed.rpm = 360
        driver.set_physical_format(changed)
        with pytest.raises(OSError):
            driver.read_sector(0, 0, 1)
        assert reader.call_count == 2

    reader.return_value = (None, decoded_track(driver, {2: b"B" * 128}))
    assert driver.read_sector(0, 0, 1) == b"B" * 128
    assert reader.call_count == 3


def test_detection_bounds_failed_hardware_reads_and_releases_cache(monkeypatch):
    driver = make_driver(monkeypatch)
    pf = deepcopy(driver.physical_format)
    pf.cylinders = gw.MAX_DETECTION_TRACK_READS + 1
    pf.track_formats[0].track_end = pf.cylinders - 1
    driver.set_physical_format(pf)
    driver.usb.read_track.side_effect = OSError("unable to read")

    with driver.probing():
        for cyl in range(pf.cylinders):
            for _ in range(5):
                with pytest.raises(OSError):
                    driver.read_sector(cyl, 0, 0)
        assert driver.usb.read_track.call_count == gw.MAX_DETECTION_TRACK_READS
    with pytest.raises(OSError):
        driver.read_sector(0, 0, 0)
    assert driver.usb.read_track.call_count == gw.MAX_DETECTION_TRACK_READS + 1
