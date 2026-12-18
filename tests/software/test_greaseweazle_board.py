"""Exercise a complete disk session through the unmocked Greaseweazle USB client."""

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


def test_write_protect_ack_preserves_pending_track_for_retry(monkeypatch, tmp_path):
    pf, image = _seed(tmp_path, "ibm_3.5_720k", b"leave unchanged")
    board = SimulatedBoard(monkeypatch, pf, image)
    c = DiskController()
    assert c.open_disk(None, "physical", allow_physical_writes=True)
    c.disk.write_sector(7, 0, 2, b"X" * 512)
    board.write_protected = True
    with pytest.raises(OSError, match="Write Protected"):
        c.driver.flush()
    assert not board.writes and not board.selected and not board.motor
    assert c.driver.dirty
    assert c.disk.read_sector(7, 0, 2) == b"X" * 512

    board.write_protected = False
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
