"""Restore complete IBM images to blank simulated media and inspect the flux."""

from hashlib import shake_256

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.soft_sector_drive import SoftSectorWriter
from fatfloppy.core.soft_sector_recording import soft_sector_image_recording
from tests.simulation.test_greaseweazle_matrix import _profiles, _with_h37_geometry
from tests.software.greaseweazle_board import SimulatedBoard
from tests.software.soft_sector_verifier import verify_written_track


@pytest.mark.slow
def test_restore_blank_360k(monkeypatch, tmp_path):
    path = tmp_path / "360k.img"
    contents = shake_256(b"HELLO.BIN").digest(12000)
    source = DiskController()
    assert source.format_disk_media("ibm_5.25_360k", file_path=str(path))
    assert source.write_file("/HELLO.BIN", contents)
    source.close_disk()

    # Distinguish sectors even in free space. A filesystem-only copy or a
    # swapped pair of otherwise empty tracks must fail this comparison.
    image = path.read_bytes()
    assert len(image) == 360 * 1024
    image = image[:32768] + shake_256(b"unused").digest(len(image) - 32768)
    path.write_bytes(image)
    assert source.open_disk(str(path))
    recording = soft_sector_image_recording(source)
    source.close_disk()

    board = SimulatedBoard(monkeypatch, recording.physical_format, None, drive="2")
    target = GreaseweazleDriver("simulated", drive="2", drive_size="5.25")
    target.read_only = False
    target.write_soft_sector_disk(recording, confirm_overwrite=True)
    assert board.closed and not board.motor and not board.selected
    positions = [(c, h) for c in range(40) for h in range(2)]
    assert board.writes == dict.fromkeys(positions, 1)
    assert list(board.writes)[-1] == (0, 0)
    for i, position in enumerate(positions):
        start = i * 9 * 512
        assert verify_written_track(board, *position) == image[start : start + 9 * 512]

    # A new controller must recover the file using only persisted flux.
    fresh = DiskController()
    assert fresh.open_disk(None, "physical", "2", "5.25")
    assert fresh.read_file("/HELLO.BIN") == contents
    fresh.close_disk()
    assert board.closed and not board.motor and not board.selected
    assert board.writes == dict.fromkeys(positions, 1)


def _source_image(profile, tmp_path):
    path = tmp_path / "source.img"
    source = DiskController()
    assert source.format_disk_media(profile.name, file_path=str(path))
    assert source.write_file("/HELLO.TXT", b"floppies" * 64)
    source.close_disk()

    # Raw IMG tracks store their sectors in increasing ID order, even for
    # CP/M software skew and the 21-sector interleaved PC formats.
    pf = profile.physical_format
    last = pf.get_track_format(pf.cylinders - 1, pf.heads - 1)
    size = last.sectors_per_track * last.bytes_per_sector
    image = path.read_bytes()[:-size] + shake_256(b"last track").digest(size)
    if profile.name in {"hdos_5.25_200k_dssd", "hdos_5.25_400k_dssd"}:
        image = _with_h37_geometry(image, pf.cylinders)
    if profile.name == "cpm_8_ssdd_imsai_mixed":
        image = shake_256(b"IMSAI boot track").digest(26 * 128) + image[26 * 128 :]
    path.write_bytes(image)
    assert source.open_disk(str(path), format_info={"format_name": profile.name})
    recording = soft_sector_image_recording(source)
    assert recording.profile_name == profile.name
    source.close_disk()
    return recording, image


def _write_sample(target, recording, positions):
    """Prepare the complete recording, then exercise only selected tracks."""
    writer = SoftSectorWriter(target, recording)

    def write_tracks():
        for i, track in enumerate(recording.tracks):
            if (track.cylinder, track.head) in positions:
                target.usb.seek(track.cylinder, track.head)
                writer._write(writer.masters[i])
                writer._verify(track)

    try:
        target._connect()
        target._run_selected(write_tracks)
    finally:
        target.close()


@pytest.mark.slow
@pytest.mark.parametrize(
    "profile",
    [p for p in _profiles() if p.name != "ibm_5.25_360k"],
    ids=lambda p: p.name,
)
def test_restore_profile(monkeypatch, tmp_path, profile):
    recording, image = _source_image(profile, tmp_path)
    pf = profile.physical_format
    board = SimulatedBoard(monkeypatch, pf, None, drive="2")
    target = GreaseweazleDriver("simulated", drive="2", drive_size=recording.drive_size)
    target.read_only = False
    if profile.name == "cpm_8_ssdd_imsai_mixed":
        # A full revolution of 26 FM boot sectors followed by 76 MFM tracks.
        positions = {(c, 0) for c in range(77)}
        target.write_soft_sector_disk(recording, confirm_overwrite=True)
    else:
        # Sample both ends of each recording region to bound CI time.
        positions = {
            pos
            for tf in pf.track_formats
            for pos in ((tf.track_start, tf.head_start), (tf.track_end, tf.head_end))
        }
        _write_sample(target, recording, positions)

    assert board.closed and not board.motor and not board.selected
    assert board.writes == dict.fromkeys(positions, 1)
    offset = 0
    for c in range(pf.cylinders):
        for h in range(pf.heads):
            tf = pf.get_track_format(c, h)
            size = tf.sectors_per_track * tf.bytes_per_sector
            if (c, h) in positions:
                assert (
                    verify_written_track(board, c, h) == image[offset : offset + size]
                )
            offset += size
    assert offset == len(image)

    if profile.name == "cpm_8_ssdd_imsai_mixed":
        fresh = DiskController()
        assert fresh.open_disk(None, "physical", "2", "8")
        assert fresh.detect_format()[0] == profile.name
        assert fresh.read_file("/HELLO.TXT") == b"floppies" * 64
        fresh.close_disk()
