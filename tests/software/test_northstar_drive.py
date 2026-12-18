"""North Star hardware operations through the real USB command layer."""

import pytest

from fatfloppy.core.drive_activity import report_drive_activity
from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.driver_factory import DriverFactory
from fatfloppy.core.northstar import NORTHSTAR_FORMATS, northstar_geometry

from .northstar_board import NorthStarBoard


def _drive(monkeypatch, recording="northstar.fm.ss", *, blank=False, step=1, rpm=300):
    size = NORTHSTAR_FORMATS[recording]
    pf = northstar_geometry(size)
    data = bytes(i % 251 for i in range(size))
    board = NorthStarBoard(
        monkeypatch,
        pf,
        None if blank else data,
        drive="1",
        step=step,
        rpm=rpm,
        first_sector=10,
    )
    driver = DriverFactory.create(
        "physical",
        "simulated",
        drive_size="5.25",
        drive_letter="1",
        double_step=step == 2,
        northstar_format=recording,
        drive_settings=DriveSettings(50000, 25000, 15, 1000, False),
    )
    return driver, board, data


@pytest.mark.parametrize(
    "recording,rpm,step",
    [
        ("northstar.fm.ss", 297, 1),
        ("northstar.mfm.ss", 303, 1),
        ("northstar.mfm.ds", 360, 2),
    ],
)
def test_capture_snapshot(monkeypatch, recording, rpm, step):
    driver, board, data = _drive(monkeypatch, recording, step=step, rpm=rpm)
    events = []
    original = board.delays
    with report_drive_activity(lambda *event: events.append(event)):
        driver.initialize()
    pf = board.pf
    assert driver.physical_format == pf
    assert driver.image_data == data and driver.read_only
    assert events[-1][1:] == (pf.cylinders, pf.cylinders)
    assert set(board.reads) == {
        (c * step, h) for c in range(35) for h in range(pf.logical_view_sides)
    }
    assert board.delay_writes[0][:4] == (50000, 25000, 15, 1000)
    assert board.delays == original and board.pin2_writes == [False, True]
    assert (
        not driver.allows_geometry_override and not driver.supports_in_place_formatting
    )
    driver.set_physical_format(pf)
    with pytest.raises(ValueError):
        driver.set_physical_format(northstar_geometry(89600 if step == 2 else 358400))
    assert (
        driver.run_track_batch(lambda: driver.read_sector(pf.cylinders - 1, 0, 9))
        == data[-pf.bytes_per_sector :]
    )
    assert driver.describe_sector(0, 0, 0).sector_id == 0
    with pytest.raises(ValueError):
        driver.read_sector(0, 0, 10)
    driver.read_only = False
    with pytest.raises(PermissionError):
        driver.write_sector(0, 0, 1, bytes(pf.bytes_per_sector))
    with pytest.raises(PermissionError), driver.formatting():
        pytest.fail("in-place formatting must be disabled")
    driver.close()
    assert board.closed and board.motor_starts == 1 and not board.writes


def test_stop_read_discards_partial_capture(monkeypatch):
    driver, board, _ = _drive(monkeypatch)
    cancellation = report_drive_activity(lambda *_: None, lambda: len(board.reads) >= 2)
    with cancellation, pytest.raises(InterruptedError):
        driver.initialize()
    assert board.closed and not board.motor and not board.selected
    assert not driver.initialized and not driver.image_data and not board.writes


@pytest.mark.parametrize(
    "failure", ["360", "missing", "soft", "short", "blank", "encoding"]
)
def test_refuse_invalid_recordings(monkeypatch, failure):
    driver, board, _ = _drive(
        monkeypatch, rpm=360 if failure == "360" else 300, blank=failure == "blank"
    )
    board.first_sector = 0
    if failure == "missing":
        board.holes = board.holes[:-1]
    elif failure == "soft":
        board.holes = (0,)
    elif failure == "short":
        board.holes = (*board.holes[:-1], board.ticks * 97 // 100)
    elif failure == "encoding":
        board.tracks[0, 0] = tuple(range(100, board.ticks, 120))
    with pytest.raises(OSError, match="300 RPM|11 pulses|No recorded flux|Unreadable"):
        driver.initialize()
    assert board.closed and not driver.initialized and not driver.image_data
    assert not board.writes and set(board.reads) == {(0, 0)}
