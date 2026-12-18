"""Offline fault injection for serial reads and firmware checks."""

from unittest.mock import Mock

import pytest

from fatfloppy.core import greaseweazle_transport as transport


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
