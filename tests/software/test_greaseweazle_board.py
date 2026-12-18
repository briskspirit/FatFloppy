"""Exercise a complete disk session through the unmocked Greaseweazle USB client."""

from dataclasses import replace
from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.ownership import Entry, OwnershipIndex
from fatfloppy.core.search import search_contents
from fatfloppy.core.search_pattern import BytePattern

from .greaseweazle_board import SimulatedBoard


def _seed(tmp_path, profile, contents):
    source = DiskController()
    path = tmp_path / "disk.img"
    assert source.format_disk_media(profile, file_path=str(path))
    assert source.write_file("/HELLO.TXT", contents)
    geometry = source.physical_format
    source.close_disk()
    # IMG bytes already occupy physical sector-ID order on these disks.
    return geometry, path.read_bytes()


@pytest.mark.parametrize(
    "name, size, drive",
    [
        ("ibm_5.25_360k", "5.25", "B"),
        ("ibm_3.5_1.44m", "3.5", "A"),
        ("ibm_8_250k", "8", "1"),
    ],
)
def test_real_usb_client_file_round_trip(monkeypatch, tmp_path, name, size, drive):
    original = b"-" * 510 + b"FLOPPY"
    pf, image = _seed(tmp_path, name, original)
    board = SimulatedBoard(monkeypatch, pf, image, drive=drive)
    c = DiskController()
    assert c.open_disk(None, "physical", drive, size, allow_physical_writes=True)
    assert c.driver.measured_rpm == pf.rpm
    assert c.detect_format()[0] == name
    assert "HELLO.TXT" in {f["name"] for f in c.list_directory()}
    entry = Entry("/HELLO.TXT", "HELLO.TXT", "/", size=len(original))
    index = OwnershipIndex(c.filesystem, [entry])
    matches = search_contents(c.disk, index, BytePattern(b"FLOPPY")).matches
    assert len(matches) == 1
    assert [part.length for part in matches[0].parts] == [2, 4]
    for part in matches[0].parts:
        assert index.owners(part.lba)[0][0] == entry
    assert c.read_file(entry.path) == original
    assert not board.writes

    replacement = bytes(range(256)) * 5
    assert c.write_file(entry.path, replacement)
    c.close_disk()
    assert board.closed and board.writes
    assert not board.selected and not board.motor

    # A fresh mount cannot use cached controller bytes. Only flux returned by
    # WriteFlux on the wire has changed since the original mount.
    fresh = DiskController()
    assert fresh.open_disk(None, "physical", drive, size)
    assert fresh.read_file(entry.path) == replacement
    with pytest.raises(PermissionError):
        fresh.write_file(entry.path, original)
    fresh.close_disk()
    assert board.closed and not board.motor and not board.selected


def test_double_step_reads_40_track_disk_in_360_rpm_drive(monkeypatch, tmp_path):
    pf, image = _seed(tmp_path, "ibm_5.25_360k", b"Old PC")
    marker = bytes(range(256)) * 2
    board = SimulatedBoard(
        monkeypatch, pf, image[:-512] + marker, drive="1", step=2, rpm=360
    )
    c = DiskController()
    assert c.open_disk(
        None, "physical", "1", "5.25", double_step=True, allow_physical_writes=True
    )
    assert c.driver.measured_rpm == 360
    assert c.read_file("/HELLO.TXT") == b"Old PC"
    assert c.disk.read_sector(39, 1, 8) == marker
    assert board.reads[78, 1] and all(cyl % 2 == 0 for cyl, _ in board.reads)
    with pytest.raises(PermissionError):
        c.write_file("/HELLO.TXT", b"blocked")
    c.close_disk()
    assert not board.writes


def _sequential_recording(pf):
    """Record sector IDs 1..26 around the spindle without any BIOS skew."""
    return replace(
        pf,
        track_formats=[
            replace(
                tf,
                interleave=1,
                sector_translation_table=None,
                software_interleave=False,
            )
            for tf in pf.track_formats
        ],
    )


def test_mixed_fm_mfm_cpm_round_trip(monkeypatch, tmp_path):
    name = "cpm_8_ssdd_imsai_mixed"
    original = bytes(range(128)) * 5
    pf, image = _seed(tmp_path, name, original)
    board = SimulatedBoard(monkeypatch, _sequential_recording(pf), image, drive="0")
    c = DiskController()
    assert c.open_disk(None, "physical", "0", "8", allow_physical_writes=True)
    assert c.detect_format()[0] == name
    assert c.read_file("/HELLO.TXT") == original
    assert c.write_file("/HELLO.TXT", original[::-1])
    c.close_disk()
    assert board.reads[0, 0] and board.writes
    assert c.open_disk(None, "physical", "0", "8")
    assert c.read_file("/HELLO.TXT") == original[::-1]
    c.close_disk()


@pytest.mark.parametrize(
    "filename, name, count",
    [
        ("disk1.img", "cpm_8_sssd_250k_interleave6", 30),
        ("disk17.imd", "cpm_8_ssdd_imsai_mixed", 36),
    ],
)
def test_cpm_software_skew_preserves_real_files(monkeypatch, filename, name, count):
    path = Path(__file__).parents[1] / "resources" / "CPM" / filename
    image = DiskController()
    assert image.open_disk(str(path))
    expected = {
        f["name"]: image.read_file("/" + f["name"]) for f in image.list_directory()
    }
    assert len(expected) == count and None not in expected.values()
    pf = _sequential_recording(image.physical_format)
    if path.suffix == ".imd":
        # Take the records directly by ID. Using filesystem-level reads to
        # seed the board would silently apply the skew before the test began.
        assert all(
            list(t.sector_num_map) == list(range(1, 27))
            for t in image.driver.tracks.values()
        )
        data = b"".join(
            image.driver._read_original_sector(cyl, 0, sector_id)
            for cyl in range(pf.cylinders)
            for sector_id in range(1, 27)
        )
    else:
        data = path.read_bytes()
    image.close_disk()

    board = SimulatedBoard(monkeypatch, pf, data)
    c = DiskController()
    assert c.open_disk(None, "physical", "A", "8", allow_physical_writes=True)
    assert c.detect_format()[0] == name
    assert {f["name"] for f in c.list_directory()} == expected.keys()
    assert not board.writes
    assert c.write_file("/NEWTEST.TXT", b"T" * 512)
    c.close_disk()
    assert board.writes

    assert c.open_disk(None, "physical", "A", "8")
    assert c.read_file("/NEWTEST.TXT") == b"T" * 512
    for filename, original in expected.items():
        assert c.read_file("/" + filename) == original, filename
    c.close_disk()


def test_hdos_h47_preserves_scanned_mfm_geometry(monkeypatch, tmp_path):
    name = "hdos_8_1m_dsdd"
    pf, image = _seed(tmp_path, name, b"Hello H47")
    board = SimulatedBoard(monkeypatch, pf, image, drive="1")
    c = DiskController()
    assert c.open_disk(None, "physical", "1", "8")
    assert c.detect_format()[0] == name
    assert "HELLO.TXT" in {f["name"] for f in c.list_directory()}
    assert c.read_file("/HELLO.TXT") == b"Hello H47"
    with pytest.raises(PermissionError):
        c.write_file("/HELLO.TXT", b"blocked")
    c.close_disk()
    assert not board.writes

    assert c.open_disk(None, "physical", "1", "8", allow_physical_writes=True)
    assert c.write_file("/HELLO.TXT", b"Updated H47")
    c.close_disk()
    assert board.writes
    assert c.open_disk(None, "physical", "1", "8")
    assert c.read_file("/HELLO.TXT") == b"Updated H47"
    c.close_disk()


def test_hdos_h37_ambiguous_track_count_stays_read_only(monkeypatch, tmp_path):
    pf, image = _seed(tmp_path, "hdos_5.25_200k_dssd", b"Hello H37")
    board = SimulatedBoard(monkeypatch, pf, image)
    c = DiskController()
    assert c.open_disk(None, "physical", "A", "5.25", allow_physical_writes=True)
    assert c.read_file("/HELLO.TXT") == b"Hello H37"
    assert "Multiple physical profiles" in c.write_block_reason
    with pytest.raises(PermissionError):
        c.write_file("/HELLO.TXT", b"blocked")
    c.close_disk()
    assert not board.writes


def test_write_protect_ack_preserves_pending_track_for_retry(monkeypatch, tmp_path):
    pf, image = _seed(tmp_path, "ibm_3.5_720k", b"leave unchanged")
    board = SimulatedBoard(monkeypatch, pf, image)
    c = DiskController()
    assert c.open_disk(None, "physical", allow_physical_writes=True)
    c.disk.write_sector(7, 0, 2, b"X" * 512)
    board.write_protected = True
    before = board.motor_starts
    with pytest.raises(OSError, match="Write Protected"):
        c.driver.flush()
    assert board.motor_starts == before + 1
    assert "Write Protected" in c.driver.last_write_error
    assert not board.writes and not board.selected and not board.motor
    assert c.driver.dirty
    assert c.disk.read_sector(7, 0, 2) == b"X" * 512

    board.write_protected = False
    c.driver.flush()
    assert c.driver.last_write_error is None
    assert board.motor_starts == before + 2
    assert not board.selected and not board.motor
    c.close_disk()
    assert board.closed and board.writes == {(7, 0): 1}
    assert c.open_disk(None, "physical")
    assert c.disk.read_sector(7, 0, 2) == b"X" * 512
    assert c.read_file("/HELLO.TXT") == b"leave unchanged"
    c.close_disk()


def test_failed_read_deselects_drive_and_retry_recovers(monkeypatch, tmp_path):
    pf, image = _seed(tmp_path, "ibm_3.5_720k", b"original")
    board = SimulatedBoard(monkeypatch, pf, image)
    c = DiskController()
    assert c.open_disk(None, "physical")

    def no_flux(cyl, head):
        if (cyl, head) == (79, 1):
            raise OSError("Simulated USB read failure")

    board.before_read = no_flux
    lba = pf.total_sectors - 1
    assert c.disk.inspect_sector(lba).data is None
    assert not board.selected and not board.motor
    board.before_read = None
    assert c.disk.inspect_sector(lba).data == image[-512:]
    assert not board.writes
    c.close_disk()


def test_loss_of_index_after_first_pulse_stops_initialization(monkeypatch, tmp_path):
    pf, data = _seed(tmp_path, "ibm_5.25_360k", b"index")
    board = SimulatedBoard(monkeypatch, pf, data)

    def truncated(track, ticks, indices):
        index, _ring = track
        assert indices == 3 and board.sample_freq * 2 < ticks < board.sample_freq * 3
        # Flux continues, but the firmware stops the stream at the deadline.
        return b"\x01" + index + b"\x60" * 100 + b"\x00"

    board._read_stream = truncated
    c = DiskController()
    assert not c.open_disk(None, "physical", "A", "5.25")
    assert "Lost floppy index pulses" in c.last_open_error
    assert board.closed and not board.selected and not board.motor and not board.writes
