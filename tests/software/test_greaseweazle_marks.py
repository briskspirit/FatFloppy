"""Deleted data marks belong to recovered sectors, including the first read."""

from unittest.mock import Mock

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers import greaseweazle as gw

from .physical_backend import decoded_track, make_driver
from .test_greaseweazle_rewrite import make_media


def marked_disk(monkeypatch, name="ibm_3.5_720k"):
    driver, drive = make_media(monkeypatch, name)
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    track = drive.make_track(0, 0)
    next(s for s in track.sectors if s.idam.r == 2).dam.mark = gw.ibm.Mark.DDAM
    drive.install(track)
    drive.reads.clear()
    return disk, drive


@pytest.mark.parametrize("name", ["ibm_3.5_720k", "ibm_8_250k"])
@pytest.mark.parametrize("scan", [False, True])
def test_inspector_shows_deleted_on_first_read_and_after_verified_edit(
    monkeypatch, name, scan
):
    disk, drive = marked_disk(monkeypatch, name)
    driver = disk.driver
    if scan:
        driver.using_custom_diskdef = False
    assert not disk.sector_info(1).flags
    assert not drive.reads
    first = disk.inspect_sector(1)
    assert first.info.flags == {"deleted"}
    assert first.data == b"\x02" * first.info.size
    assert disk.inspect_sector(1) == first
    assert disk.sector_info(1) == first.info
    assert not disk.inspect_sector(0).info.flags
    assert drive.reads == {(0, 0): 1}

    driver.using_custom_diskdef = True
    replacement = b"X" * first.info.size
    disk.write_sector(0, 0, 1, replacement)
    assert disk.sector_info(1).flags == {"deleted", "modified"}
    disk.flush()
    assert drive.writes == {(0, 0): 1}
    reads = drive.reads.copy()
    edited = disk.inspect_sector(1)
    assert edited.info == first.info
    assert edited.data == replacement
    assert drive.reads == reads

    driver.set_physical_format(driver.physical_format)
    assert not disk.sector_info(1).flags
    assert disk.inspect_sector(1) == edited
    assert drive.reads[0, 0] == reads[0, 0] + 1


def test_verified_track_supplies_marks_even_without_a_prior_read(monkeypatch):
    disk, drive = marked_disk(monkeypatch)
    disk.write_sector(0, 0, 0, b"X" * 512)
    assert not drive.reads
    disk.flush()
    reads = drive.reads.copy()
    assert disk.inspect_sector(1).info.flags == {"deleted"}
    assert not disk.inspect_sector(0).info.flags
    assert drive.reads == reads


def test_probe_restores_marks_and_close_forgets_previous_disk(monkeypatch):
    disk, drive = marked_disk(monkeypatch)
    driver = disk.driver
    with driver.probing():
        for _ in range(2):
            driver.set_physical_format(driver.physical_format)
            disk.read_sector(0, 0, 0)
            assert disk.sector_info(1).flags == {"deleted"}
        assert drive.reads == {(0, 0): 1}

    driver.close()
    assert not disk.sector_info(1).flags
    track = drive.make_track(0, 0)
    track.sectors[1].dam.data = b"Y" * 512
    drive.install(track)
    fresh = disk.inspect_sector(1)
    assert not fresh.info.flags
    assert fresh.data == b"Y" * 512


def test_retry_keeps_marks_with_recovered_bytes_and_ignores_bad_crc(monkeypatch):
    driver = make_driver(monkeypatch)
    partial = decoded_track(driver, {1: b"A" * 128})
    for sector in partial.sectors:
        sector.dam.mark = gw.ibm.Mark.DDAM
    retry = decoded_track(driver, {2: b"B" * 128})
    reader = Mock(side_effect=[(None, partial), (None, retry)])
    monkeypatch.setattr(gw.read, "read_with_retry", reader)
    assert driver.read_sector(0, 0, 0) == b"A" * 128
    assert not driver.describe_sector(0, 0, 1).flags
    assert driver.read_sector(0, 0, 1) == b"B" * 128
    assert driver.read_sector(0, 0, 0) == b"A" * 128
    assert driver.describe_sector(0, 0, 0).flags == {"deleted"}
    assert not driver.describe_sector(0, 0, 1).flags
    assert reader.call_count == 2
