"""Small simulated USB backend using real Greaseweazle track definitions."""

from types import SimpleNamespace
from unittest.mock import Mock

from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat


def make_driver(monkeypatch):
    monkeypatch.setattr(
        gw.util, "usb_open", Mock(side_effect=AssertionError("hardware forbidden"))
    )
    monkeypatch.setattr(
        gw.util, "with_drive_selected", lambda fn, *_args, **_kwargs: fn()
    )
    driver = gw.GreaseweazleDriver()
    driver.initialized = True
    driver.physical_format = PhysicalFormat(
        1,
        1,
        300,
        False,
        128,
        [TrackFormat(0, 0, 0, 0, 2, "MFM", 250, bytes_per_sector=128)],
    )
    driver._create_and_set_custom_diskdef()
    driver.usb = SimpleNamespace(
        seek=Mock(), write_track=Mock(), read_track=Mock(), sample_freq=24000000
    )
    driver.drive_obj = object()
    driver.drive_ticks_per_rev = None
    driver.measured_rpm = 300
    return driver


def decoded_track(driver, payloads):
    """Unspecified IDs retain the real decoder's unrecovered placeholder state."""
    track = driver.fmt_cls.track_map[(0, 0)].mk_track(0, 0)
    for sector in track.sectors:
        if sector.idam.r in payloads:
            sector.dam.data = bytearray(payloads[sector.idam.r])
            sector.crc = sector.idam.crc = sector.dam.crc = 0
    return track
