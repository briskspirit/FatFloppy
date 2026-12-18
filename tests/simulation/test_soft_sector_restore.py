"""Restore complete IBM images to blank simulated media and inspect the flux."""

import os
from hashlib import shake_256

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drive_diagnostics import run_drive_diagnostics
from fatfloppy.core.drive_presets import timing_presets
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.filesystem_registry import FilesystemRegistry
from fatfloppy.core.soft_sector_drive import SoftSectorWriter
from fatfloppy.core.soft_sector_recording import soft_sector_image_recording
from tests.simulation.test_greaseweazle_matrix import _profiles, _with_h37_geometry
from tests.software.greaseweazle_board import SimulatedBoard
from tests.software.imd_fixtures import _td0_crc
from tests.software.soft_sector_verifier import verify_written_track
from tests.software.timed_soft_board import MODELS, TimedSoftBoard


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
    exhaustive = os.environ.get("FATFLOPPY_FULL_RESTORE") == "1"
    # Exercise retiming on both sides of nominal speed in the longer sweep.
    rpm = pf.rpm + (3 if pf.heads == 1 else -3) if exhaustive else pf.rpm
    board = SimulatedBoard(monkeypatch, pf, None, drive="2", rpm=rpm)
    target = GreaseweazleDriver("simulated", drive="2", drive_size=recording.drive_size)
    target.read_only = False
    mixed = profile.name == "cpm_8_ssdd_imsai_mixed"
    if exhaustive or mixed:
        # Always include the transition from FM boot sectors to MFM data.
        positions = {(c, h) for c in range(pf.cylinders) for h in range(pf.heads)}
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

    if exhaustive or mixed:
        fresh = DiskController()
        info = None if mixed else {"format_name": profile.name}
        assert fresh.open_disk(
            None, "physical", "2", recording.drive_size, format_info=info
        )
        assert fresh.detect_format()[0] == profile.name
        assert fresh.read_file("/HELLO.TXT") == b"floppies" * 64
        fresh.close_disk()
        assert board.closed and not board.motor and not board.selected


@pytest.mark.slow
@pytest.mark.parametrize("model", MODELS, ids=lambda m: f"{m.preset}-{m.rpm}")
def test_restore_then_diagnose_mechanism(monkeypatch, tmp_path, model):
    """Exercise the full seek sequence under the mechanism's timing limits."""
    profile = FilesystemRegistry.get_all_formats()[model.recording]
    recording, _ = _source_image(profile, tmp_path)
    size = recording.drive_size
    pf = recording.physical_format
    double = model.cylinders == 80 and pf.cylinders == 40
    settings = timing_presets(size)[model.preset]
    board = TimedSoftBoard(monkeypatch, pf, None, model, step=2 if double else 1)
    initial = board.delays
    driver = GreaseweazleDriver(
        "simulated",
        drive="2",
        drive_size=size,
        drive_settings=settings,
        double_step=double,
    )
    driver.read_only = False
    if double:
        # The 300 RPM JU-475-2 can read this disk with double stepping,
        # but must never be used to create it.
        with pytest.raises(PermissionError):
            driver.write_soft_sector_disk(recording, confirm_overwrite=True)
        assert not board.motor_starts and not board.writes
        return
    driver.write_soft_sector_disk(recording, confirm_overwrite=True)
    assert board.closed and not board.motor and not board.selected
    assert board.motor_starts == 1 and board.delays == initial
    assert len(board.writes) == pf.cylinders * pf.heads
    # Seek to the last cylinder, write back to zero, then verify outwards.
    assert board.steps >= 3 * (pf.cylinders - 1) and board.reversals >= 2
    if pf.heads == 2:
        assert board.side_changes >= 4 * pf.cylinders - 2

    written = board.writes.copy()
    board.write_protected = True
    report = run_drive_diagnostics(
        "simulated", "2", size, drive_settings=settings, check_head_1=pf.heads == 2
    )
    assert not report.warnings, report
    assert f"{model.rpm:.1f} RPM" in report.summary
    assert "C0/H0 on return" in report.details
    assert board.writes == written and board.delays == initial
    assert board.closed and not board.motor and not board.selected
    assert (board.cylinder, board.head) == (0, 0)


def _archive(image, pf, extension, deleted):
    """Build a single-sided 250 kbps recording without FatFloppy's encoders."""
    track = pf.get_track_format(0, 0)
    fm = track.encoding == "FM"
    assert pf.heads == 1 and track.rate == 250
    count, size = track.sectors_per_track, track.bytes_per_sector
    code = size.bit_length() - 8
    # At equal bit rates the archive's controller clock code doubles for FM.
    imd = extension == "imd"
    if imd:
        raw = bytearray(b"IMD 1.18: synthetic capture\r\n\x1a")
    else:
        header = b"TD" + bytes([0, 0, 21, 0x82 if fm else 0, 6 if fm else 1, 0, 0, 1])
        raw = bytearray(header + _td0_crc(header).to_bytes(2, "little"))
    for c in range(pf.cylinders):
        if imd:
            raw.extend([0 if fm else 5, c, 0, count, code])
            raw.extend(range(1, count + 1))
        else:
            header = bytes([count, c, 0])
            raw.extend(header + bytes([_td0_crc(header) & 255]))
        for sector_id in range(1, count + 1):
            start = (c * count + sector_id - 1) * size
            data = image[start : start + size]
            marked = c == pf.cylinders - 1 and sector_id in deleted
            if imd:
                if marked and len(set(data)) == 1:
                    raw.extend([4, data[0]])  # Compressed deleted record.
                    continue
                raw.append(3 if marked else 1)
            else:
                raw.extend(
                    [c, 0, sector_id, code, 4 if marked else 0, _td0_crc(data) & 255]
                )
                if marked and len(set(data)) == 1:
                    raw.extend([5, 0, 1])  # Four-byte pattern block.
                    raw.extend((size // 2).to_bytes(2, "little"))
                    raw.extend(data[:2])
                    continue
                raw.extend((size + 1).to_bytes(2, "little"))
                raw.append(0)
            raw.extend(data)
    if not imd:
        raw.append(255)
    return bytes(raw)


@pytest.mark.slow
@pytest.mark.parametrize("extension", ["imd", "td0"])
@pytest.mark.parametrize("name", ["ibm_5.25_160k", "ibm_8_250k"])
def test_restore_archive_deleted_marks(monkeypatch, tmp_path, name, extension):
    profile = FilesystemRegistry.get_all_formats()[name]
    pf = profile.physical_format
    _, image = _source_image(profile, tmp_path)
    tf = pf.get_track_format(0, 0)
    # Capture one ordinary and one compressed deleted record on the final track.
    deleted = {2, tf.sectors_per_track}
    size = tf.bytes_per_sector
    image = image[:-size] + b"X" * size
    path = tmp_path / f"marked.{extension}"
    path.write_bytes(_archive(image, pf, extension, deleted))
    source = DiskController()
    assert source.open_disk(str(path), format_info={"format_name": name})
    recording = soft_sector_image_recording(source)
    source.close_disk()

    board = SimulatedBoard(monkeypatch, pf, None, drive="2")
    target = GreaseweazleDriver("simulated", drive="2", drive_size=recording.drive_size)
    target.read_only = False
    target.write_soft_sector_disk(recording, confirm_overwrite=True)
    assert board.closed and not board.motor and not board.selected
    assert len(board.writes) == pf.cylinders
    length = size * tf.sectors_per_track
    for c in range(pf.cylinders):
        marks = deleted if c == pf.cylinders - 1 else ()
        actual = verify_written_track(board, c, 0, deleted_ids=marks)
        assert actual == image[c * length : (c + 1) * length]


@pytest.mark.slow
def test_early_compaq_dos_boot_sector_and_command_interpreter(monkeypatch):
    from hashlib import sha256
    from pathlib import Path

    path = Path(__file__).parents[1] / "resources/nobpb_fat12/msdos125_compaq_320k.img"
    c = DiskController()
    selection = {"format_name": "ibm_5.25_320k"}
    assert c.open_disk(str(path), format_info=selection)
    recording = soft_sector_image_recording(c)
    c.close_disk()
    board = SimulatedBoard(
        monkeypatch, recording.physical_format, None, drive="A", rpm=299.25
    )
    target = GreaseweazleDriver("simulated", drive_size="5.25")
    target.read_only = False
    target.write_soft_sector_disk(recording, confirm_overwrite=True)
    assert (
        b"".join(verify_written_track(board, c, h) for c in range(40) for h in range(2))
        == path.read_bytes()
    )
    fresh = DiskController()
    assert fresh.open_disk(None, "physical", "A", "5.25", format_info=selection)
    assert (
        sha256(fresh.read_file("/COMMAND.COM")).hexdigest()
        == "0af288bee46707849a05441d3dd98872498d324c63d58801d58dfebc4d12ea37"
    )
    fresh.close_disk()
