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


def test_demo_target_is_the_same_virtual_drive(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QMessageBox

    app = QApplication.instance() or QApplication(["demo", "-platform", "offscreen"])
    monkeypatch.setattr(demo, "sleep", lambda _seconds: None)
    window = demo.create_demo(monkeypatch, tmp_path, True)
    window.show()
    reviewed = []

    def select(dialog):
        assert (
            dialog.device.text() == "Simulated Greaseweazle"
            and not dialog.device.isEnabled()
        )
        assert (
            dialog.drive_combo.currentData() == "2"
            and not dialog.drive_combo.isEnabled()
        )
        dialog.allow_writes.click()
        return 1

    def review(_parent, _title, message, *_args):
        reviewed.append(message)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(demo.DemoTarget, "exec", select)
    monkeypatch.setattr(QMessageBox, "warning", review)
    try:
        path = tmp_path / "test.nsi"
        path.write_bytes(b"X" * 89600)
        window.disk_manager.open_disk_image_by_path(str(path))
        assert window.write_northstar_action.isEnabled()
        window.write_northstar_action.trigger()
        assert len(reviewed) == 1 and "Simulated Greaseweazle" in reviewed[0]
        assert "verified" in window.statusBar().currentMessage()
        window.close_disk_action.trigger()

        def choose(dialog):
            QTimer.singleShot(0, dialog.ok_button.click)
            return demo.DemoPicker.exec(dialog)

        monkeypatch.setattr(demo.NorthStarPicker, "exec", choose)
        window.open_physical_floppy()
        assert window.controller.driver.image_data == path.read_bytes()
        window.close_disk_action.trigger()
    finally:
        window.close()
        app.processEvents()
