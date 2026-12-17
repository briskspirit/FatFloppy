"""Compare emitted bit rates and bytes with independent nominal IBM decoders."""

from copy import deepcopy

import pytest
from greaseweazle.flux import Flux

from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.filesystem_registry import FilesystemRegistry

from .physical_backend import make_driver


@pytest.mark.parametrize(
    "name, rpm, rate",
    [
        ("ibm_3.5_1.44m", 300, 500),
        ("ibm_5.25_1.2m", 360, 500),
        ("ibm_8_250k", 360, 250),
        ("ibm_3.5_800k", 300, 250),
        ("ibm_3.5_1.68m", 300, 500),
        ("ibm_3.5_1.72m", 300, 500),
    ],
)
def test_emitted_flux_matches_nominal_track(monkeypatch, name, rpm, rate):
    driver = make_driver(monkeypatch)
    pf = FilesystemRegistry.get_all_formats()[name].physical_format
    driver.set_physical_format(pf)
    tf = pf.get_track_format(0, 0)
    track = driver.fmt_cls.mk_track(0, 0)
    assert track.time_per_rev == pytest.approx(60 / rpm)
    cells = len(track.master_track().bits)
    assert cells * rpm / 120_000 == pytest.approx(rate, rel=0.01)

    expected = {}
    for index in range(tf.sectors_per_track):
        payload = bytes([index]) * tf.bytes_per_sector
        driver.write_sector(0, 0, index, payload)
        expected[index + tf.id_start] = payload
    flux = Flux(
        [driver.usb.sample_freq * 60 / rpm],
        driver._convert_to_flux(0, 0),
        driver.usb.sample_freq,
    )
    decoder = gw.ibm.IBMTrack(0, 0, gw.ibm.Mode[tf.encoding])
    decoder.time_per_rev = 60 / rpm
    decoder.clock = 0.0005 / rate
    decoder.decode_flux(flux)
    assert {
        s.idam.r: bytes(s.dam.data) for s in decoder.sectors if not s.crc
    } == expected


@pytest.mark.parametrize("encoding, spt", [("GCR", 9), ("MFM", 80)])
def test_unrepresentable_track_has_no_write_codec(monkeypatch, encoding, spt):
    driver = make_driver(monkeypatch)
    pf = deepcopy(driver.physical_format)
    pf.track_formats[0].encoding = encoding
    pf.track_formats[0].sectors_per_track = spt
    driver.set_physical_format(pf)
    assert driver.fmt_cls is None
    driver.usb.write_track.assert_not_called()
