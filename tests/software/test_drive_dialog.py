"""The drive picker is usable before connecting USB and never probes it on the GUI thread."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from fatfloppy.gui.dialogs import DriveSelectionDialog


@pytest.fixture
def drive_dialog(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(
        "fatfloppy.core.drivers.greaseweazle.open_board",
        lambda *_args, **_kwargs: pytest.fail("dialog attempted USB I/O"),
    )
    dialog = DriveSelectionDialog()
    yield dialog
    dialog.deleteLater()
    app.processEvents()


def test_offline_picker_defaults_and_drive_bus(drive_dialog):
    d = drive_dialog
    assert d.get_selection() == ("A", "3.5", {})
    assert d.ok_button.isEnabled() and not d.allow_writes.isChecked()
    assert d.double_step.isHidden()
    for drive in ("A", "B", "0", "1", "2", "3"):
        d.drive_combo.setCurrentIndex(d.drive_combo.findData(drive))
        assert d.get_selection()[0] == drive


def test_double_stepping_locks_writes_and_filters_geometry(drive_dialog):
    d = drive_dialog
    d.size_combo.setCurrentIndex(d.size_combo.findData("5.25"))
    assert not d.double_step.isHidden()
    assert d.format_combo.findData("ibm_5.25_1.2m") >= 0
    d.allow_writes.setChecked(True)
    d.double_step.setChecked(True)
    assert not d.allow_writes.isEnabled() and not d.allow_writes.isChecked()
    assert d.format_combo.findData("ibm_5.25_360k") >= 0
    assert d.format_combo.findData("ibm_5.25_1.2m") < 0
    d.format_combo.setCurrentIndex(d.format_combo.findData("custom"))
    assert d.get_selection()[2]["cylinders"] == 40
    assert d.format_widgets["cylinders_spin"].maximum() == 40
    assert not d.format_widgets["rpm_combo"].isEnabled()
    d.size_combo.setCurrentIndex(d.size_combo.findData("8"))
    assert d.double_step.isHidden() and not d.double_step.isChecked()
    assert d.get_selection()[2]["cylinders"] == 77
    assert d.allow_writes.isEnabled() and not d.allow_writes.isChecked()


def test_image_only_recordings_never_appear_as_physical_profiles(drive_dialog):
    from fatfloppy.core.controller import DiskController
    from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver

    d = drive_dialog
    d.size_combo.setCurrentIndex(d.size_combo.findData("5.25"))
    assert d.format_combo.findData("hdos_5.25_100k") == -1
    assert d.format_combo.findData("cpm_5.25_100k") == -1
    c = DiskController()
    c._drive_size_hint = "5.25"
    c.driver = GreaseweazleDriver(drive_size="5.25")
    for name in ("hdos_5.25_100k", "cpm_5.25_100k", "ibm_3.5_1.44m"):
        with pytest.raises(ValueError, match="incompatible"):
            c._apply_user_format({"format_name": name})


def test_custom_geometry_scrolls_and_the_access_warning_matches_the_session(
    drive_dialog,
):
    d = drive_dialog
    d.show()
    assert "Close Disk" in d.access_hint.text()
    d.allow_writes.click()
    assert "permanently damage" in d.access_hint.text()
    d.format_combo.setCurrentIndex(d.format_combo.findData("custom"))
    QApplication.processEvents()
    assert d.params_area.isVisible() and d.ok_button.isVisible()
    assert d.params_area.verticalScrollBar().maximum() > 0
    d.format_combo.setCurrentIndex(0)
    assert d.params_area.isHidden()
