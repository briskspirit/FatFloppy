"""A seek after the initial preflight can still land on the wrong track."""

from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers import greaseweazle as gw

from .greaseweazle_board import SimulatedBoard
from .test_greaseweazle_rewrite import make_media


def test_missed_return_step_cannot_overwrite_and_verify_the_adjacent_track(monkeypatch):
    c = DiskController()
    geometry = c.known_formats["ibm_5.25_360k"].physical_format
    data = (
        Path(__file__).parents[1] / "resources/populated_read_test_360k.img"
    ).read_bytes()
    board = SimulatedBoard(monkeypatch, geometry, data, drive="1")
    assert c.open_disk(
        None,
        "physical",
        drive_letter="1",
        drive_size="5.25",
        allow_physical_writes=True,
    )
    driver = c.driver
    driver.write_sector(5, 0, 0, b"X" * 512)
    driver.write_sector(8, 0, 0, b"Y" * 512)
    seek = driver.usb.seek
    offset = 0

    def miss(cylinder, head):
        nonlocal offset
        # Lose a step going back from the last checked track. The offset
        # persists through readback, so a misplaced write could verify.
        if board.cylinder == 8 and cylinder == 5:
            offset = 1
        seek(cylinder + offset, head)

    monkeypatch.setattr(driver.usb, "seek", miss)
    with pytest.raises(OSError, match="sector address"):
        driver.flush()
    assert offset and not board.writes and not board.selected and not board.motor
    assert driver.dirty_tracks == {(5, 0), (8, 0)}
    assert driver.dirty_sectors[5, 0] == {1: b"X" * 512}

    # Correct the fault and retry. No seek may intervene between checking
    # the landing and sending the write command.
    last_read = None

    def position(cylinder, head):
        nonlocal last_read
        last_read = None
        seek(cylinder, head)

    def read(cylinder, head):
        nonlocal last_read
        last_read = (cylinder, head)

    def write(cylinder, head):
        assert last_read == (cylinder, head)

    monkeypatch.setattr(driver.usb, "seek", position)
    board.before_read = read
    board.before_write = write
    c.close_disk()
    assert board.closed and board.writes == {(5, 0): 1, (8, 0): 1}


@pytest.mark.parametrize("change", ["payload", "mark"])
def test_post_preflight_change_stops_only_unwritten_tracks(monkeypatch, change):
    driver, drive = make_media(monkeypatch)
    driver.write_sector(3, 0, 0, b"X" * 512)
    driver.write_sector(6, 0, 0, b"Y" * 512)
    write_track = drive.write_track

    def alter_next_track(**kwargs):
        write_track(**kwargs)
        if drive.position != (3, 0):
            return
        track = drive.make_track(6, 0)
        if change == "payload":
            # Even the sector we intend to replace must still match.
            track.sectors[0].dam.data = b"Z" * 512
        else:
            track.sectors[1].dam.mark = gw.ibm.Mark.DDAM
        drive.install(track)

    monkeypatch.setattr(drive, "write_track", alter_next_track)
    with pytest.raises(OSError, match="changed"):
        driver.flush()
    assert drive.writes == {(3, 0): 1}
    assert driver.dirty_sectors == {(6, 0): {1: b"Y" * 512}}
    assert driver.dirty_tracks == {(6, 0)}
