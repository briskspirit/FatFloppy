"""Open each interactive demo using the normal Qt picker and worker."""

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from . import demo


@pytest.mark.parametrize("northstar", [False, True])
def test_demo_opens_virtual_floppy(monkeypatch, tmp_path, northstar):
    app = QApplication.instance() or QApplication(["demo", "-platform", "offscreen"])
    monkeypatch.setattr(demo, "sleep", lambda _seconds: None)
    window = demo.create_demo(monkeypatch, tmp_path, northstar)
    errors = []
    window.disk_manager.error_occurred.disconnect()
    window.disk_manager.error_occurred.connect(
        lambda title, text: errors.append((title, text))
    )
    run_picker = demo.DemoPicker.exec

    def accept(dialog):
        assert dialog.get_selection() == ("2", "5.25", {})
        assert not dialog.drive_combo.isEnabled()
        assert not dialog.device.isEnabled()
        if northstar:
            assert dialog.northstar_format == "northstar.fm.ss"
            assert not dialog.format_combo.isEnabled()
        else:
            assert dialog.northstar_format is None
        QTimer.singleShot(0, dialog.ok_button.click)
        return run_picker(dialog)

    monkeypatch.setattr(demo.DemoPicker, "exec", accept)
    window.show()
    try:
        window.open_physical_floppy()
        assert not errors
        controller = window.controller
        assert controller.driver.read_only
        assert controller.driver.driver_category == "physical"
        if northstar:
            assert controller.read_file("/HELLO").startswith(
                b"HELLO FROM A NORTH STAR HORIZON"
            )
        else:
            assert controller.read_file("/TEST.TXT")
        window.close_disk_action.trigger()
        assert not window.controller
    finally:
        window.close()
        app.processEvents()
