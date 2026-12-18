"""Exercise the real drive picker and threaded open without USB hardware."""

from threading import get_ident

from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.gui.dialogs import DriveSelectionDialog

from .sector_fixtures import make_sector_window  # noqa: F401


def choose_drive(dialog):
    dialog.device.setText("  test-port ")
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData("5.25"))
    dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("1"))
    return 1


def test_connection_failure_preserves_the_image_and_explains_why(
    sector_window, monkeypatch
):
    w = sector_window
    previous = w.controller
    main = get_ident()
    attempts = []

    def unavailable(device):
        attempts.append((device, get_ident()))
        raise OSError("Test port is already in use")

    errors = []
    monkeypatch.setattr(DriveSelectionDialog, "exec", choose_drive)
    monkeypatch.setattr(gw, "open_board", unavailable)
    w.disk_manager.error_occurred.disconnect()
    w.disk_manager.error_occurred.connect(
        lambda _title, message: errors.append(message)
    )
    w.open_physical_floppy()
    assert len(attempts) == 1 and attempts[0][0] == "test-port"
    assert attempts[0][1] != main
    assert w.controller is previous
    assert w.controller.read_file("/FIRST.TXT") == b"Text on the disk.\n"
    assert len(errors) == 1 and "Test port is already in use" in errors[0]
