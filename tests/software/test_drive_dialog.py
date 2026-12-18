"""The drive picker is usable before connecting USB and never probes it on the GUI thread."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialogButtonBox

from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.h17_recording import H17_FORMATS
from fatfloppy.core.northstar import NORTHSTAR_FORMATS, northstar_geometry
from fatfloppy.gui.dialogs import (
    DriveSelectionDialog,
    DriveSettingsDialog,
    SaveAsDialog,
)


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


def test_drive_settings_commit_only_when_accepted(drive_dialog):
    d = drive_dialog
    d.show()
    assert d.drive_settings == DriveSettings()
    assert d.settings_hint.text() == d.drive_settings.summary
    initial = DriveSettings(step_us=8000, pin2=False)
    d.set_drive_settings(initial)
    loaded = []

    def edit(button):
        dialog = QApplication.activeModalWidget()
        loaded.append(dialog.get_settings())
        dialog.timing_preset.setCurrentText("Belt drive")
        dialog.findChild(QDialogButtonBox).button(button).click()

    QTimer.singleShot(0, lambda: edit(QDialogButtonBox.StandardButton.Cancel))
    d.settings_button.click()
    assert d.drive_settings == initial
    assert d.settings_hint.text() == initial.summary

    QTimer.singleShot(0, lambda: edit(QDialogButtonBox.StandardButton.Ok))
    d.settings_button.click()
    assert loaded == [initial, initial]
    assert d.drive_settings == DriveSettings(
        select_us=50000, step_us=25000, settle_ms=15, motor_ms=1000, pin2=False
    )
    assert d.settings_hint.isVisible()
    assert d.settings_hint.text() == d.drive_settings.summary
    assert not d.allow_writes.isChecked()
    assert d.get_selection() == ("A", "3.5", {})


def test_delay_overrides_distinguish_board_default_from_zero(drive_dialog):
    dialog = DriveSettingsDialog(DriveSettings(), drive_dialog, drive_size="3.5")
    dialog.show()
    fields = (dialog.select_us, dialog.step_us, dialog.settle_ms, dialog.motor_ms)
    for field in fields:
        assert (field.minimum(), field.maximum()) == (-1, 65535)
        assert field.text() == "Board default"
    dialog.timing_preset.setCurrentText("Belt drive")
    assert dialog.get_settings().pin2 is None
    dialog.select_us.setValue(0)
    dialog.step_us.setValue(65535)
    dialog.motor_ms.selectAll()
    QTest.keyClick(dialog.motor_ms, Qt.Key.Key_Backspace)
    dialog.pin2.setCurrentIndex(dialog.pin2.findText("High (H)"))
    assert dialog.get_settings() == DriveSettings(
        select_us=0, step_us=65535, settle_ms=15, motor_ms=None, pin2=True
    )
    dialog.pin2.setCurrentIndex(dialog.pin2.findText("Low (L)"))
    assert dialog.get_settings().pin2 is False
    dialog.reset_button.click()
    assert dialog.get_settings() == DriveSettings()
    assert dialog.pin2.currentText() == "Unchanged"
    dialog.reject()


def test_drive_overrides_never_follow_a_different_port_or_drive(drive_dialog):
    d = drive_dialog
    restored = DriveSettings(motor_ms=1500, pin2=True)
    d.device.setText("COM4")
    d.set_drive_settings(restored)
    d.allow_writes.setChecked(True)
    d.size_combo.setCurrentIndex(d.size_combo.findData("5.25"))
    assert not d.drive_settings.active and not d.allow_writes.isChecked()
    d.set_drive_settings(restored)
    d.format_combo.setCurrentIndex(d.format_combo.findData("ibm_5.25_360k"))
    d.double_step.setChecked(True)
    assert d.drive_settings == restored
    assert d.settings_hint.text() == restored.summary

    d.double_step.setChecked(False)
    for drive in ("B", "0", "3", "A"):
        d.allow_writes.setChecked(True)
        d.drive_combo.setCurrentIndex(d.drive_combo.findData(drive))
        assert not d.drive_settings.active and not d.allow_writes.isChecked()
        assert d.settings_hint.text() == DriveSettings().summary
        d.set_drive_settings(restored)
    d.allow_writes.setChecked(True)
    d.device.setText("COM7")
    assert not d.drive_settings.active and not d.allow_writes.isChecked()
    d.set_drive_settings(restored)
    d.device.clear()
    assert not d.drive_settings.active


@pytest.mark.parametrize(
    "recording,short_name,description",
    [
        ("northstar.fm.ss", "SSSD", "One side, single density, 256 bytes"),
        ("northstar.mfm.ss", "SSDD", "One side, double density, 512 bytes"),
        ("northstar.mfm.ds", "DSDD", "Two sides, double density, 512 bytes"),
    ],
)
def test_northstar_picker_requires_explicit_525_recording_and_locks_double_step(
    drive_dialog, recording, short_name, description
):
    d = drive_dialog
    d.show()
    assert d.format_combo.findData(recording) == -1
    assert not d.northstar_format and d.recording_hint.isHidden()
    d.size_combo.setCurrentIndex(d.size_combo.findData("5.25"))
    settings = DriveSettings(step_us=25000, pin2=False)
    d.set_drive_settings(settings)
    assert not d.northstar_format and "soft sectors" in d.format_combo.currentText()
    d.format_combo.setCurrentIndex(d.format_combo.findData(recording))
    assert d.northstar_format == recording
    assert short_name in d.format_combo.currentText()
    assert d.get_selection() == ("A", "5.25", {})
    assert (
        d.recording_hint.isVisible()
        and "10 sector holes plus an index hole" in d.recording_hint.text()
    )
    assert description in d.recording_hint.text()
    assert d.params_area.isHidden() and "35-track" in d.double_step.text()
    assert d.allow_writes.isEnabled() and not d.allow_writes.isChecked()
    d.allow_writes.click()
    d.double_step.click()
    assert d.northstar_format == recording and d.drive_settings == settings
    assert not d.allow_writes.isEnabled() and not d.allow_writes.isChecked()
    d.double_step.click()
    assert d.allow_writes.isEnabled() and not d.allow_writes.isChecked()
    d.format_combo.setCurrentIndex(d.format_combo.findData("ibm_5.25_360k"))
    assert not d.northstar_format and d.recording_hint.isHidden()
    assert d.get_selection()[2] == {"format_name": "ibm_5.25_360k"}
    assert "40-track" in d.double_step.text()
    d.format_combo.setCurrentIndex(d.format_combo.findData(recording))
    d.size_combo.setCurrentIndex(d.size_combo.findData("8"))
    assert d.format_combo.findData(recording) == -1
    assert not d.northstar_format and d.recording_hint.isHidden()


@pytest.mark.parametrize("filesystem", [None, "NSDOS", "CPM"])
def test_physical_northstar_exports_preserve_nsi_order(
    drive_dialog, tmp_path, filesystem
):
    drive_dialog.controller = SimpleNamespace(
        filesystem=SimpleNamespace(filesystem_type=filesystem) if filesystem else None
    )
    geometry = northstar_geometry(NORTHSTAR_FORMATS["northstar.mfm.ds"])
    dialog = SaveAsDialog(None, "physical", drive_dialog, geometry)
    assert dialog.driver_combo.count() == 1
    dialog.directory_input.setText(str(tmp_path))
    assert dialog.get_selection() == (str(tmp_path / "disk.nsi"), "IMG")
    for suffix in (".img", ".dsk", ".imd", ".other", ""):
        name = "archive" + suffix
        dialog.file_name_input.setText(name)
        if filesystem and suffix in (".img", ".dsk"):
            assert dialog.get_selection() == (str(tmp_path / name), "IMG")
        else:
            with pytest.raises(ValueError, match="nsi"):
                dialog.get_selection()


def test_sa400_step_interval_is_separate_from_belt_preset(drive_dialog):
    dialog = DriveSettingsDialog(
        DriveSettings(pin2=False), drive_dialog, drive_size="5.25"
    )
    dialog.timing_preset.setCurrentText("Shugart SA400")
    assert dialog.get_settings() == DriveSettings(50000, 40000, 15, 1000, False)
    dialog.timing_preset.setCurrentText("Belt drive")
    assert dialog.get_settings() == DriveSettings(50000, 25000, 15, 1000, False)
    dialog.reset_button.click()
    assert dialog.get_settings() == DriveSettings()


@pytest.mark.parametrize("allow_raw", [True, False])
def test_h17_capture_defaults_to_headers_and_limits_raw_exports(
    drive_dialog, tmp_path, allow_raw
):
    from fatfloppy.core.filesystem_registry import FilesystemRegistry

    geometry = FilesystemRegistry.get_all_formats()["hdos_5.25_100k"].physical_format
    drive_dialog.controller = SimpleNamespace(
        driver=SimpleNamespace(h17_format="h17.40.ss", h17_raw_export=allow_raw)
    )
    dialog = SaveAsDialog(None, "physical", drive_dialog, geometry)
    dialog.directory_input.setText(str(tmp_path))
    assert dialog.get_selection() == (str(tmp_path / "disk.h17disk"), "H17")
    assert "sector headers" in dialog.capture_hint.text()
    assert ("Raw" in dialog.capture_hint.text()) == allow_raw
    for suffix in (".h17", ".h8d", ".img", ".dsk", ".imd", ".other", ""):
        name = "heath" + suffix
        dialog.file_name_input.setText(name)
        if suffix == ".h17":
            assert dialog.get_selection() == (str(tmp_path / name), "H17")
        elif allow_raw and suffix in (".h8d", ".img", ".dsk"):
            assert dialog.get_selection() == (str(tmp_path / name), "IMG")
        else:
            with pytest.raises(ValueError, match="h17disk"):
                dialog.get_selection()

    # A soft-sector drive can have the same sector count and size.
    drive_dialog.controller.driver.h17_format = None
    normal = SaveAsDialog(None, "physical", drive_dialog, geometry)
    assert normal.get_selection()[1] == "IMG"


@pytest.mark.parametrize("recording", H17_FORMATS)
def test_h17_picker_limits_track_pitch_and_preserves_drive_settings(
    drive_dialog, recording
):
    d = drive_dialog
    d.show()
    assert d.format_combo.findData(recording) == -1
    d.size_combo.setCurrentIndex(d.size_combo.findData("5.25"))
    assert d.h17_format is None
    settings = DriveSettings(select_us=50000, step_us=40000, pin2=False)
    d.set_drive_settings(settings)
    d.format_combo.setCurrentIndex(d.format_combo.findData(recording))
    tracks, heads = H17_FORMATS[recording]
    assert d.h17_format == recording and d.northstar_format is None
    assert d.get_selection() == ("A", "5.25", {})
    assert "Heathkit H17" in d.format_combo.currentText()
    assert f"{tracks} tracks" in d.format_combo.currentText()
    assert f"{heads} side" in d.format_combo.currentText()
    assert "10 sector holes plus an index hole" in d.recording_hint.text()
    assert d.double_step.isVisible() == (tracks == 40)
    assert not d.allow_writes.isChecked() and d.allow_writes.isEnabled()
    if tracks == 40:
        d.allow_writes.click()
        d.double_step.click()
        assert d.h17_format == recording
        assert not d.allow_writes.isChecked() and not d.allow_writes.isEnabled()
        assert d.format_combo.findData("h17.80.ss") == -1
        assert d.format_combo.findData("h17.80.ds") == -1
        d.double_step.click()
    assert d.drive_settings == settings
    d.format_combo.setCurrentIndex(d.format_combo.findData("northstar.fm.ss"))
    assert d.h17_format is None and d.northstar_format == "northstar.fm.ss"
    assert d.double_step.isVisible()
    d.size_combo.setCurrentIndex(d.size_combo.findData("8"))
    assert d.format_combo.findData(recording) == -1


@pytest.mark.parametrize(
    "size,recording,tracks,holes,rpm",
    [
        ("5.25", "mits.mini", 35, 16, 300),
        ("8", "mits.8", 77, 32, 360),
    ],
)
def test_altair_picker_requires_correct_drive_and_explicit_recording(
    drive_dialog, size, recording, tracks, holes, rpm
):
    d = drive_dialog
    d.show()
    assert d.format_combo.findData(recording) == -1
    d.size_combo.setCurrentIndex(d.size_combo.findData(size))
    assert "soft sectors" in d.format_combo.currentText()
    assert not d.mits_format and not d.recording_options
    d.format_combo.setCurrentIndex(d.format_combo.findData(recording))
    assert d.mits_format == recording and not d.h17_format and not d.northstar_format
    assert "MITS Altair" in d.format_combo.currentText()
    assert d.get_selection() == ("A", size, {})
    assert d.recording_options == {"mits_format": recording}
    assert d.params_area.isHidden() and d.recording_hint.isVisible()
    assert not d.allow_writes.isChecked()
    for hint in (
        f"{tracks} tracks",
        f"{rpm} RPM",
        f"{holes} sector holes plus an index hole",
    ):
        assert hint in d.recording_hint.text()
    if size == "8":
        assert d.double_step.isHidden()
        assert (
            "pin 2" in d.recording_hint.text() and "adapter" in d.recording_hint.text()
        )
        assert "FD400 preset" in d.recording_hint.text()
    else:
        assert "88-MDS preset" in d.recording_hint.text()
        assert d.double_step.isVisible() and "35-track" in d.double_step.text()
        d.allow_writes.click()
        d.double_step.click()
        assert d.mits_format == recording and not d.allow_writes.isEnabled()
        assert not d.allow_writes.isChecked()
        assert "360 RPM" in d.recording_hint.text()
        assert "88-MDS" not in d.recording_hint.text()
    d.size_combo.setCurrentIndex(
        d.size_combo.findData("8" if size == "5.25" else "5.25")
    )
    assert d.format_combo.findData(recording) == -1
    assert not d.mits_format and not d.recording_options and d.recording_hint.isHidden()
    assert not d.double_step.isChecked()


@pytest.mark.parametrize("recording", ["mits.8", "mits.mini"])
def test_altair_save_as_keeps_complete_dsk_frames(drive_dialog, tmp_path, recording):
    from pathlib import Path

    from fatfloppy.core.controller import DiskController

    source = (
        "lifeboat_cpm22_8inch.dsk"
        if recording == "mits.8"
        else "synthetic_altair_mini.dsk"
    )
    c = DiskController()
    assert c.open_disk(str(Path(__file__).parents[1] / "resources/mits" / source))
    drive_dialog.controller = SimpleNamespace(
        driver=SimpleNamespace(mits_format=recording)
    )
    dialog = SaveAsDialog(None, "physical", drive_dialog, c.physical_format)
    c.close_disk()
    dialog.directory_input.setText(str(tmp_path))
    assert dialog.driver_combo.count() == 1
    assert dialog.get_selection() == (str(tmp_path / "disk.dsk"), "MITS_DSK")
    assert "137 bytes" in dialog.capture_hint.text()
    dialog.file_name_input.setText("ARCHIVE.DSK")
    assert dialog.get_selection() == (str(tmp_path / "ARCHIVE.DSK"), "MITS_DSK")
    for suffix in (".img", ".imd", ".nsi", ".txt", ""):
        dialog.file_name_input.setText("archive" + suffix)
        with pytest.raises(ValueError, match="dsk"):
            dialog.get_selection()


@pytest.mark.parametrize(
    "size,recording,model,step,settle,motor",
    [
        ("5.25", "mits.mini", "Altair 88-MDS", 45000, 5, 1000),
        ("8", "mits.8", "Pertec FD400", 10000, 20, 5000),
    ],
)
def test_altair_drive_presets_are_explicit_and_keep_pin2(
    drive_dialog, monkeypatch, size, recording, model, step, settle, motor
):
    d = drive_dialog
    d.size_combo.setCurrentIndex(d.size_combo.findData(size))
    assert (
        DriveSettingsDialog(DriveSettings(), d, drive_size=size).timing_preset.findText(
            model
        )
        == -1
    )
    d.format_combo.setCurrentIndex(d.format_combo.findData(recording))
    assert d.drive_settings == DriveSettings()
    d.set_drive_settings(DriveSettings(pin2=False))

    def choose(dialog):
        assert dialog.timing_preset.findText(model) >= 0
        dialog.timing_preset.setCurrentText(model)
        return 1

    monkeypatch.setattr(DriveSettingsDialog, "exec", choose)
    d.settings_button.click()
    assert d.drive_settings == DriveSettings(50000, step, settle, motor, False)
    assert d.settings_hint.text() == d.drive_settings.summary
    assert not d.allow_writes.isChecked()


def test_altair_tg43_is_limited_to_8_inch_writes_and_resets_on_profile_change(
    drive_dialog, monkeypatch
):
    d = drive_dialog
    with pytest.raises(ValueError, match="TG43"):
        d.set_drive_settings(DriveSettings(tg43=True))
    d.size_combo.setCurrentIndex(d.size_combo.findData("8"))
    d.format_combo.setCurrentIndex(d.format_combo.findData("mits.8"))
    d.set_drive_settings(DriveSettings(step_us=18000, pin2=False))

    def choose(dialog):
        assert dialog.pin2.currentData() is False
        dialog.pin2.setCurrentIndex(dialog.pin2.findData("tg43"))
        assert dialog.get_settings() == DriveSettings(step_us=18000, tg43=True)
        dialog.timing_preset.setCurrentText("Pertec FD400")
        return 1

    monkeypatch.setattr(DriveSettingsDialog, "exec", choose)
    d.settings_button.click()
    expected = DriveSettings(50000, 10000, 20, 5000, tg43=True)
    assert d.drive_settings == expected and "TG43" in d.settings_hint.text()
    assert not d.allow_writes.isChecked()
    restored = DriveSettingsDialog(
        expected, d, drive_size="8", mits_format=d.mits_format
    )
    assert restored.pin2.currentData() == "tg43"
    restored.pin2.setCurrentIndex(restored.pin2.findData(True))
    assert restored.get_settings() == DriveSettings(50000, 10000, 20, 5000, True)
    restored.reset_button.click()
    assert restored.get_settings() == DriveSettings()
    d.format_combo.setCurrentIndex(0)
    assert d.drive_settings == DriveSettings(50000, 10000, 20, 5000)
    assert "TG43" not in d.settings_hint.text()
    for fmt in (None, "mits.mini", "h17.40.ss", "northstar.fm.ss"):
        normal = DriveSettingsDialog(
            d.drive_settings, d, drive_size="5.25", mits_format=fmt
        )
        assert normal.pin2.findData("tg43") == -1
    d.format_combo.setCurrentIndex(d.format_combo.findData("mits.8"))
    assert not d.drive_settings.tg43
    d.set_drive_settings(expected)
    d.allow_writes.setChecked(True)
    d.device.setText("COM7")
    assert not d.drive_settings.active and not d.allow_writes.isChecked()
    d.set_drive_settings(expected)
    d.size_combo.setCurrentIndex(d.size_combo.findData("5.25"))
    assert not d.drive_settings.tg43


def test_timing_dropdown_tracks_manual_edits_defaults_and_session_reload(drive_dialog):
    def settings_dialog(settings):
        return DriveSettingsDialog(
            settings, drive_dialog, drive_size="8", mits_format="mits.8"
        )

    dialog = settings_dialog(DriveSettings(tg43=True))
    dialog.show()
    combo = dialog.timing_preset
    assert combo.currentText() == "Board defaults"
    assert combo.findText("Altair 88-MDS") == -1
    combo.setFocus()
    QTest.keyClick(combo, Qt.Key.Key_End)
    assert combo.currentText() == "Pertec FD400"
    assert dialog.get_settings() == DriveSettings(50000, 10000, 20, 5000, tg43=True)
    assert (
        settings_dialog(dialog.get_settings()).timing_preset.currentText()
        == "Pertec FD400"
    )

    dialog.step_us.selectAll()
    QTest.keyClicks(dialog.step_us, "12500")
    custom = DriveSettings(50000, 12500, 20, 5000, tg43=True)
    assert dialog.get_settings() == custom
    assert combo.currentIndex() == -1 and combo.placeholderText() == "Custom"
    restored = settings_dialog(custom)
    assert restored.get_settings() == custom
    assert restored.timing_preset.currentIndex() == -1
    dialog.step_us.setValue(10000)
    assert combo.currentText() == "Pertec FD400"
    combo.setCurrentText("Board defaults")
    assert dialog.get_settings() == DriveSettings(tg43=True)
    dialog.reset_button.click()
    assert dialog.get_settings() == DriveSettings()
    assert combo.currentText() == "Board defaults"
    dialog.reject()


def test_drive_write_guard_fields_round_trip_without_changing_pin(drive_dialog):
    current = DriveSettings(min_pre_write_us=150, min_post_write_us=1200, pin2=False)
    dialog = DriveSettingsDialog(current, drive_dialog, drive_size="3.5")
    assert dialog.get_settings() == current
    assert dialog.timing_preset.currentIndex() == -1
    assert "Post-write ≥ 1200 µs" in current.summary
    dialog.min_pre_write_us.setValue(500)
    assert dialog.get_settings().min_pre_write_us == 500
    dialog.timing_preset.setCurrentText("Board defaults")
    assert dialog.get_settings() == DriveSettings(pin2=False)


@pytest.mark.parametrize(
    "size,models",
    [
        ("3.5", {"Sony MP-F53W", "TEAC FD-35HFN-22"}),
        (
            "5.25",
            {
                "Shugart SA400",
                "Tandon TM100-1 / -2",
                "TEAC FD-55A / B",
                "TEAC FD-55E / F / G",
                "Panasonic JU-475-2",
            },
        ),
        ("8", {"Shugart SA800 / SA801", "Shugart SA850 / SA851"}),
    ],
)
def test_timing_presets_follow_drive_size_and_restore_exact_choices(
    drive_dialog, monkeypatch, size, models
):
    d = drive_dialog
    d.size_combo.setCurrentIndex(d.size_combo.findData(size))
    d.set_drive_settings(DriveSettings(pin2=False))

    def choose(dialog):
        combo = dialog.timing_preset
        assert {combo.itemText(i) for i in range(combo.count())} == {
            "Belt drive",
            "Board defaults",
            *models,
        }
        for name in sorted(models):
            combo.setCurrentText(name)
            settings = dialog.get_settings()
            assert settings.pin2 is False and not settings.tg43
            restored = DriveSettingsDialog(settings, d, drive_size=size)
            assert restored.timing_preset.currentText() == name
            assert restored.get_settings() == settings
            assert restored.sizeHint().width() < 500
            restored.reject()
        return 1

    monkeypatch.setattr(DriveSettingsDialog, "exec", choose)
    d.settings_button.click()
    assert d.drive_settings.active and d.drive_settings.pin2 is False
    assert not d.allow_writes.isChecked()
