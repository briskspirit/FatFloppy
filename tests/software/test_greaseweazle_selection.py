"""Exercise bus selection through the pinned Greaseweazle drive helper."""

from argparse import ArgumentTypeError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from greaseweazle.usb import BusType

from fatfloppy.core.driver_factory import DriverFactory
from fatfloppy.core.drivers import greaseweazle as gw


@pytest.mark.parametrize(
    "selector, bus, unit",
    [
        ("A", BusType.IBMPC, 0),
        ("B", BusType.IBMPC, 1),
        ("0", BusType.Shugart, 0),
        ("1", BusType.Shugart, 1),
        ("2", BusType.Shugart, 2),
        ("3", BusType.Shugart, 3),
    ],
)
def test_drive_selects_correct_bus_on_requested_device(
    monkeypatch, selector, bus, unit
):
    board = Mock(sample_freq=72_000_000)
    board.read_track.return_value = SimpleNamespace(ticks_per_rev=14_400_000)
    connect = Mock(return_value=board)
    monkeypatch.setattr(gw, "open_board", connect)
    driver = DriverFactory.create("physical", "test-port", drive_letter=selector)
    assert driver.validate_for_opening(None) == (True, None)
    driver.initialize()
    connect.assert_called_once_with("test-port")
    board.set_bus_type.assert_called_once_with(bus.value)
    board.drive_select.assert_called_once_with(unit)
    board.drive_motor.assert_any_call(unit, True)
    board.drive_motor.assert_called_with(unit, False)
    board.drive_deselect.assert_called_once_with()
    assert driver.measured_rpm == 300
    driver.close()
    board.ser.close.assert_called_once_with()


def test_unsupported_selector_cannot_open_a_port(monkeypatch):
    connect = Mock(side_effect=AssertionError("hardware forbidden"))
    monkeypatch.setattr(gw, "open_board", connect)
    driver = gw.GreaseweazleDriver(drive="4")
    assert not driver.validate_for_opening(None)[0]
    with pytest.raises(ArgumentTypeError):
        driver.initialize()
    connect.assert_not_called()
