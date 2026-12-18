"""A matching track layout does not prove that the mounted disk is still present."""

import pytest

from fatfloppy.core.controller import DiskController

from .greaseweazle_media import MemoryDrive
from .test_greaseweazle_rewrite import make_media


def test_identical_fat_boot_sector_does_not_permit_overwriting_swapped_disk(
    monkeypatch, tmp_path
):
    profile = "ibm_3.5_720k"

    def image(name, data):
        controller = DiskController()
        path = tmp_path / f"{name}.img"
        assert controller.format_disk_media(profile, file_path=str(path))
        assert controller.save_file_to_image(f"/{name}.TXT", data)
        controller.close_disk()
        return path.read_bytes()

    original = image("FIRST", b"original")
    replacement = image("SECOND", b"precious")
    assert original[:512] == replacement[:512]
    controller = DiskController()
    drive = MemoryDrive(
        monkeypatch, controller.known_formats[profile].physical_format, original
    )
    assert controller.open_disk(None, "physical", allow_physical_writes=True)
    assert controller.read_file("/FIRST.TXT") == b"original"
    drive.data = replacement
    drive.flux.clear()
    with pytest.raises(OSError):
        controller.write_file("/FIRST.TXT", b"replaced")
    assert not drive.writes
    assert controller.driver.dirty
    drive.data = original
    drive.flux.clear()
    controller.close_disk()


@pytest.mark.parametrize("changed", [(0, 0), (0, 1), (4, 1)])
def test_preflight_rechecks_cached_bytes_before_any_write(monkeypatch, changed):
    driver, drive = make_media(monkeypatch)
    for track in [(0, 0), (0, 1), (2, 0), (4, 1)]:
        assert driver.read_sector(*track, 0) == b"\x01" * 512
    driver.write_sector(1, 1, 0, b"A" * 512)
    driver.write_sector(4, 1, 0, b"B" * 512)
    replacement = drive.make_track(*changed)
    replacement.sectors[0].dam.data = b"X" * 512
    drive.install(replacement)
    drive.reads.clear()
    with pytest.raises(OSError, match="changed"):
        driver.flush()
    assert not drive.writes
    assert (2, 0) not in drive.reads
    assert driver.dirty_tracks == {(1, 1), (4, 1)}

    drive.install(drive.make_track(*changed))
    driver.flush()
    assert drive.writes == {(1, 1): 1, (4, 1): 1}
    assert not driver.dirty
    # Our own successful edits are the new baseline.
    driver.write_sector(4, 1, 1, b"C" * 512)
    driver.flush()
    assert driver.read_sector(4, 1, 0) == b"B" * 512


@pytest.mark.parametrize("write_completed", [False, True])
def test_interrupted_track_is_retryable_but_other_tracks_still_checked(
    monkeypatch, write_completed
):
    driver, drive = make_media(monkeypatch)
    driver.read_sector(0, 0, 0)
    driver.read_sector(2, 1, 0)
    driver.write_sector(2, 1, 0, b"Y" * 512)
    write_track = drive.write_track

    def interrupted(**kwargs):
        if write_completed:
            write_track(**kwargs)
        raise OSError("USB interrupted")

    monkeypatch.setattr(drive, "write_track", interrupted)
    with pytest.raises(OSError, match="USB interrupted"):
        driver.flush()
    monkeypatch.setattr(drive, "write_track", write_track)
    replacement = drive.make_track(0, 0)
    replacement.sectors[0].dam.data = b"X" * 512
    drive.install(replacement)
    with pytest.raises(OSError, match="changed"):
        driver.flush()
    assert drive.writes[2, 1] == int(write_completed)
    drive.install(drive.make_track(0, 0))
    driver.flush()
    assert not driver.dirty
    assert driver.read_sector(2, 1, 0) == b"Y" * 512
