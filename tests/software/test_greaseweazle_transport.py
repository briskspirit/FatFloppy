"""Offline fault injection for serial reads and firmware checks."""

from unittest.mock import Mock

import pytest
from serial.tools.list_ports_common import ListPortInfo

from fatfloppy.core import greaseweazle_transport as transport
from fatfloppy.core.drive_diagnostics import run_drive_diagnostics


def _board(device):
    port = ListPortInfo(device)
    port.vid, port.pid = 0x1209, 0x4D69
    return port


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("compatible", [False, True])
def test_diagnostics_refuses_multiple_boards_before_opening_any_port(
    monkeypatch, reverse, compatible
):
    ports = [_board("COM7"), _board("COM4"), ListPortInfo("COM1")]
    if compatible:
        # Even a lower-scored compatible board may be the intended target.
        ports[1].vid = None
        ports[1].product = "gw-compat"
    if reverse:
        ports.reverse()
    monkeypatch.setattr(transport.util, "comports", lambda: ports)
    connect = Mock(side_effect=AssertionError("Unexpected serial access"))
    monkeypatch.setattr(transport, "DrivePort", connect)
    with pytest.raises(OSError, match="Multiple.*COM4, COM7"):
        run_drive_diagnostics(None, "2", "5.25")
    connect.assert_not_called()


def test_discovery_ignores_unrelated_devices_and_honors_explicit_port(monkeypatch):
    ports = [ListPortInfo("COM1")]
    monkeypatch.setattr(transport.util, "comports", lambda: ports)
    connect = Mock()
    monkeypatch.setattr(transport, "DrivePort", connect)
    monkeypatch.setattr(
        transport, "DriveUnit", lambda _: Mock(update_mode=False, update_needed=False)
    )
    with pytest.raises(OSError, match="No Greaseweazle"):
        transport.open_board(None)
    connect.assert_not_called()
    ports.append(_board("COM4"))
    transport.open_board(None)
    ports.append(_board("COM7"))
    transport.open_board("COM7")
    assert [call.args[0] for call in connect.call_args_list] == ["COM4", "COM7"]


def test_silent_or_partial_usb_replies_abort(monkeypatch):
    port = transport.DrivePort(port=None)
    monkeypatch.setattr(transport.Serial, "read", lambda _self, n: bytes(min(1, n)))
    assert port.read(0) == b""
    assert port.read(1) == b"\x00"
    with pytest.raises(TimeoutError, match="stopped responding"):
        port.read(2)
    monkeypatch.setattr(transport.Serial, "read", lambda _self, _n: b"")
    with pytest.raises(TimeoutError, match="reopen"):
        port.read(1)


@pytest.mark.parametrize(
    "mode, reason", [(True, "update mode"), (False, "Unsupported")]
)
def test_firmware_error_releases_the_port(monkeypatch, mode, reason):
    port = Mock()
    connect = Mock(return_value=port)
    monkeypatch.setattr(transport, "DrivePort", connect)
    unit = Mock(update_mode=mode, update_needed=True, major=0, minor=1)
    monkeypatch.setattr(transport, "DriveUnit", lambda _: unit)
    with pytest.raises(OSError, match=reason):
        transport.open_board("test-port")
    connect.assert_called_once_with("test-port", timeout=10, write_timeout=10)
    port.close.assert_called_once_with()
