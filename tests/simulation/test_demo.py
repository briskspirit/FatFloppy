"""Open each interactive demo using the normal Qt picker and worker."""

from pathlib import Path

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from . import demo

RESOURCES = Path(__file__).parents[1] / "resources"


@pytest.mark.parametrize("medium", ["ibm", "northstar", "h17", "altair", "altair_mini"])
def test_demo_opens_virtual_floppy(monkeypatch, tmp_path, medium):
    app = QApplication.instance() or QApplication(["demo", "-platform", "offscreen"])
    monkeypatch.setattr(demo, "sleep", lambda _seconds: None)
    window = demo.create_demo(
        monkeypatch, tmp_path, **({medium: True} if medium != "ibm" else {})
    )
    errors = []
    window.disk_manager.error_occurred.disconnect()
    window.disk_manager.error_occurred.connect(
        lambda title, text: errors.append((title, text))
    )
    run_picker = demo.DemoPicker.exec

    def accept(dialog):
        assert dialog.get_selection() == (
            "2",
            "8" if medium == "altair" else "5.25",
            {},
        )
        assert not dialog.drive_combo.isEnabled()
        assert not dialog.device.isEnabled()
        if medium == "northstar":
            assert dialog.northstar_format == "northstar.fm.ss"
            assert not dialog.format_combo.isEnabled()
        elif medium == "h17":
            assert dialog.h17_format == "h17.40.ss"
            assert not dialog.format_combo.isEnabled()
        elif medium in ("altair", "altair_mini"):
            assert dialog.mits_format == (
                "mits.8" if medium == "altair" else "mits.mini"
            )
            assert not dialog.format_combo.isEnabled()
        else:
            assert (
                dialog.northstar_format
                is dialog.h17_format
                is dialog.mits_format
                is None
            )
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
        elif medium == "altair":
            assert b"CPMOVE" in controller.read_file("/U0:MOVCPM.COM")
        elif medium == "altair_mini":
            assert b"HELLO, S-100" in controller.read_file("/HELLO")
        else:
            assert controller.read_file("/TEST.TXT")
        window.close_disk_action.trigger()
        assert not window.controller
    finally:
        window.close()
        app.processEvents()


@pytest.mark.parametrize(
    "medium,picker,target",
    [
        ("northstar", demo.NorthStarPicker, demo.DemoTarget),
        ("h17", demo.H17Picker, demo.H17Target),
        ("altair", demo.AltairPicker, demo.MITSTarget),
        ("altair_mini", demo.MiniDiskPicker, demo.MITSTarget),
    ],
)
def test_demo_target_is_the_same_virtual_drive(
    monkeypatch, tmp_path, medium, picker, target
):
    from PyQt6.QtWidgets import QMessageBox

    app = QApplication.instance() or QApplication(["demo", "-platform", "offscreen"])
    monkeypatch.setattr(demo, "sleep", lambda _seconds: None)
    h17 = medium == "h17"
    window = demo.create_demo(monkeypatch, tmp_path, **{medium: True})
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

    monkeypatch.setattr(target, "exec", select)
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
        elif medium in ("altair", "altair_mini"):
            path = tmp_path / "test.dsk"
            source = (
                "lifeboat_cpm22_8inch.dsk"
                if medium == "altair"
                else "cpm22at11_mini_5inch.dsk"
            )
            image = (RESOURCES / "mits" / source).read_bytes()
            expected = image[: 337568 if medium == "altair" else 76720]
            path.write_bytes(image)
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
        actions = (
            window.write_northstar_action,
            window.write_h17_action,
            window.write_mits_action,
        )
        assert [action.isEnabled() for action in actions] == [
            medium == "northstar",
            h17,
            medium.startswith("altair"),
        ]
        next(action for action in actions if action.isEnabled()).trigger()
        assert not errors
        assert len(reviewed) == 1 and "Simulated Greaseweazle" in reviewed[0]
        assert "verified" in window.statusBar().currentMessage()
        window.close_disk_action.trigger()

        def choose(dialog):
            QTimer.singleShot(0, dialog.ok_button.click)
            return demo.DemoPicker.exec(dialog)

        monkeypatch.setattr(picker, "exec", choose)
        window.open_physical_floppy()
        assert not errors
        assert window.controller.driver.image_data == expected
        window.close_disk_action.trigger()
    finally:
        window.close()
        app.processEvents()
