"""Open each interactive demo using the normal Qt picker and worker."""

from pathlib import Path

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from . import demo

RESOURCES = Path(__file__).parents[1] / "resources"


@pytest.mark.parametrize("medium", ["ibm", "northstar", "h17"])
def test_demo_opens_virtual_floppy(monkeypatch, tmp_path, medium):
    app = QApplication.instance() or QApplication(["demo", "-platform", "offscreen"])
    monkeypatch.setattr(demo, "sleep", lambda _seconds: None)
    window = demo.create_demo(
        monkeypatch, tmp_path, northstar=medium == "northstar", h17=medium == "h17"
    )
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
        if medium == "northstar":
            assert dialog.northstar_format == "northstar.fm.ss"
            assert not dialog.format_combo.isEnabled()
        elif medium == "h17":
            assert dialog.h17_format == "h17.40.ss"
            assert not dialog.format_combo.isEnabled()
        else:
            assert dialog.northstar_format is dialog.h17_format is None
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
        if medium == "northstar":
            assert controller.read_file("/HELLO").startswith(
                b"HELLO FROM A NORTH STAR HORIZON"
            )
        elif medium == "h17":
            assert controller.read_file("/BITS.ACM").startswith(
                (RESOURCES / "HDOS" / "BITS.ACM").read_bytes()
            )
        else:
            assert controller.read_file("/TEST.TXT")
        window.close_disk_action.trigger()
        assert not window.controller
    finally:
        window.close()
        app.processEvents()


@pytest.mark.parametrize("medium", ["northstar", "h17"])
def test_demo_target_is_the_same_virtual_drive(monkeypatch, tmp_path, medium):
    from PyQt6.QtWidgets import QMessageBox

    app = QApplication.instance() or QApplication(["demo", "-platform", "offscreen"])
    monkeypatch.setattr(demo, "sleep", lambda _seconds: None)
    h17 = medium == "h17"
    window = demo.create_demo(monkeypatch, tmp_path, northstar=not h17, h17=h17)
    window.show()
    reviewed = []
    errors = []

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

    monkeypatch.setattr(demo.H17Target if h17 else demo.DemoTarget, "exec", select)
    monkeypatch.setattr(QMessageBox, "warning", review)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda _parent, title, message, *_: errors.append((title, message)),
    )
    try:
        if h17:
            path = tmp_path / "test.h17disk"
            resource = RESOURCES / "cpm_h17" / "cpm22_h17_disk_1.h17disk"
            path.write_bytes(resource.read_bytes())
        else:
            path = tmp_path / "test.nsi"
            expected = b"X" * 89600
            path.write_bytes(expected)
        window.disk_manager.open_disk_image_by_path(str(path))
        if h17:
            expected = b"".join(
                window.controller.driver.read_sector(c, 0, s)
                for c in range(40)
                for s in range(10)
            )
        assert window.write_northstar_action.isEnabled() != h17
        assert window.write_h17_action.isEnabled() == h17
        (window.write_h17_action if h17 else window.write_northstar_action).trigger()
        assert not errors
        assert len(reviewed) == 1 and "Simulated Greaseweazle" in reviewed[0]
        assert "verified" in window.statusBar().currentMessage()
        window.close_disk_action.trigger()

        def choose(dialog):
            QTimer.singleShot(0, dialog.ok_button.click)
            return demo.DemoPicker.exec(dialog)

        monkeypatch.setattr(
            demo.H17Picker if h17 else demo.NorthStarPicker, "exec", choose
        )
        window.open_physical_floppy()
        assert not errors
        assert window.controller.driver.image_data == expected
        window.close_disk_action.trigger()
    finally:
        window.close()
        app.processEvents()
