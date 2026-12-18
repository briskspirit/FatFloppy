"""Exercise the drive settings over USB against SA400 mechanical timing."""

import pytest

from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.northstar import northstar_geometry

from .sa400_board import SA400Board


def _driver(settings):
    return GreaseweazleDriver(
        "simulated",
        drive="2",
        drive_size="5.25",
        drive_settings=settings,
        northstar_format="northstar.fm.ss",
    )


def test_sa400_capture_mechanical_delays_and_spindle_time(monkeypatch):
    raw = bytes(range(256)) * 350
    board = SA400Board(monkeypatch, northstar_geometry(len(raw)), raw)
    original = board.delays
    driver = _driver(DriveSettings(50000, 40000, 15, 1000))
    driver.initialize()
    assert driver.image_data == raw
    assert board.steps == 34
    # 50 ms select, 1 s spin-up, half a second measuring, 34 seeks and
    # 35 captures, each two 200 ms turns plus 1/30 turn before first edge.
    assert board.elapsed_us == 1_550_000 + 34 * 55_000 + 35 * 406_667
    assert board.delays == original and not board.motor
    driver.close()


@pytest.mark.parametrize(
    "settings,reason",
    [
        (DriveSettings(50000, 40000, 15, 750), "spin up"),
        (DriveSettings(0, 40000, 15, 0), "head needs"),
        (DriveSettings(50000, 40000, 9, 1000), "final step"),
        (DriveSettings(50000, 25000, 15, 1000), "between steps"),
    ],
)
def test_sa400_rejects_insufficient_delays_before_first_write(
    monkeypatch, settings, reason
):
    board = SA400Board(monkeypatch, northstar_geometry(89600), None)
    original = board.delays
    driver = _driver(settings)
    driver.read_only = False
    with pytest.raises(OSError, match=reason):
        driver.write_northstar_disk(bytes(89600), confirm_overwrite=True)
    assert board.closed and not board.motor and not board.writes
    assert board.delays == original
