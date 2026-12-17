"""Only a complete, independently checked IBM track may be rewritten."""

import pytest

from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.filesystem_registry import FilesystemRegistry

from .greaseweazle_media import MemoryDrive


def make_media(monkeypatch, name="ibm_3.5_720k"):
    pf = FilesystemRegistry.get_all_formats()[name].physical_format
    drive = MemoryDrive(monkeypatch, pf)
    driver = gw.GreaseweazleDriver()
    driver.set_physical_format(pf)
    driver.initialize()
    return driver, drive


@pytest.mark.parametrize(
    "name", ["ibm_3.5_720k", "ibm_3.5_1.68m", "ibm_5.25_1.2m", "ibm_8_250k"]
)
def test_edit_preserves_all_addresses_marks_and_other_bytes(monkeypatch, name):
    driver, drive = make_media(monkeypatch, name)
    track = drive.make_track(0, 0)
    track.sectors[1].dam.mark = gw.ibm.Mark.DDAM
    drive.install(track)
    size = len(track.sectors[0].dam.data)
    driver.write_sector(0, 0, 0, b"X" * size)
    driver.flush()

    raw = gw.ibm.IBMTrack(0, 0, track.mode)
    raw.clock = 0.0005 / drive.pf.track_formats[0].rate
    raw.time_per_rev = 60 / drive.pf.rpm
    raw.decode_flux(drive.flux[0, 0])
    assert [(s.idam.r, s.dam.mark, s.dam.data) for s in raw.sectors if not s.crc] == [
        (s.idam.r, s.dam.mark, b"X" * size if s.idam.r == 1 else s.dam.data)
        for s in track.sectors
    ]
    assert not driver.dirty


@pytest.mark.parametrize("replace_all", [False, True])
def test_fixed_decoder_cannot_hide_an_extra_sector(monkeypatch, replace_all):
    driver, drive = make_media(monkeypatch, "ibm_3.5_800k")
    driver.set_physical_format(
        FilesystemRegistry.get_all_formats()["ibm_3.5_720k"].physical_format
    )
    for i in range(9 if replace_all else 1):
        driver.write_sector(0, 0, i, b"X" * 512)
    with pytest.raises(OSError, match="layout"):
        driver.flush()
    assert driver.dirty
    assert not drive.writes


@pytest.mark.parametrize(
    "mismatch", ["duplicate", "missing", "wrong_head", "order", "no_iam"]
)
def test_preflight_checks_every_track_before_first_write(monkeypatch, mismatch):
    driver, drive = make_media(monkeypatch)
    track = drive.make_track(0, 1)
    if mismatch == "duplicate":
        track.sectors[-1].idam.r = 1
    elif mismatch == "missing":
        track.sectors.pop()
    elif mismatch == "wrong_head":
        track.sectors[1].idam.h = 0
    elif mismatch == "order":
        track.sectors[1].idam.r, track.sectors[2].idam.r = 3, 2
    elif mismatch == "no_iam":
        track.iams.clear()
    drive.install(track)
    driver.write_sector(0, 0, 0, b"X" * 512)
    driver.write_sector(0, 1, 0, b"Y" * 512)
    with pytest.raises(OSError, match="Pre-write"):
        driver.flush()
    assert driver.dirty_tracks == {(0, 0), (0, 1)}
    assert not drive.writes


@pytest.mark.parametrize("mismatch", ["mark", "extra", "payload"])
def test_ordinary_verification_detects_damage_and_keeps_retry_data(
    monkeypatch, mismatch
):
    driver, drive = make_media(monkeypatch)
    original_write = drive.write_track

    def faulty_write(**kwargs):
        original_write(**kwargs)
        track = drive.make_track(0, 0)
        track.sectors[0].dam.data = b"X" * 512
        if mismatch == "mark":
            track.sectors[-1].dam.mark = gw.ibm.Mark.DDAM
        elif mismatch == "extra":
            track = MemoryDrive(
                monkeypatch,
                FilesystemRegistry.get_all_formats()["ibm_3.5_800k"].physical_format,
            ).make_track(0, 0)
            track.sectors[0].dam.data = b"X" * 512
        elif mismatch == "payload":
            track.sectors[1].dam.data = b"?" * 512
        drive.install(track)

    monkeypatch.setattr(drive, "write_track", faulty_write)
    driver.write_sector(0, 0, 0, b"X" * 512)
    with pytest.raises(OSError, match="verify"):
        driver.flush()
    assert driver.dirty
    assert driver.read_sector(0, 0, 1) == b"\x02" * 512


def test_cannot_truncate_or_pad_physical_writes(monkeypatch):
    driver, drive = make_media(monkeypatch)
    for n in (0, 511, 513):
        with pytest.raises(ValueError, match="size"):
            driver.write_sector(0, 0, 0, bytes(n))
    assert not driver.dirty
    assert not drive.writes


def test_explicit_profile_cannot_bypass_boot_geometry(monkeypatch):
    driver, drive = make_media(monkeypatch)
    track = drive.make_track(0, 0)
    profile = FilesystemRegistry.get_all_formats()["ibm_3.5_360k"]
    track.sectors[0].dam.data = profile.filesystem_config.to_bytes()
    drive.install(track)
    driver.write_sector(1, 0, 0, b"X" * 512)
    with pytest.raises(OSError, match="Boot parameters"):
        driver.flush()
    assert not drive.writes


@pytest.mark.parametrize("rpm", [None, 360])
def test_unconfirmed_or_incompatible_rotation_refuses_edits(monkeypatch, rpm):
    driver, drive = make_media(monkeypatch)
    driver.measured_rpm = rpm
    driver.write_sector(0, 0, 0, b"X" * 512)
    with pytest.raises(OSError, match="speed"):
        driver.flush()
    assert not drive.writes
