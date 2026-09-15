"""Advanced image creation retains the selected filesystem and requested layout."""

import copy
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtWidgets import QApplication, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.core.filesystem_registry import FilesystemRegistry
from fatfloppy.gui.dialogs import CreateImageDialog
from fatfloppy.gui.main_window import FileBrowserApp


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    settings_type = QtCore.QSettings
    settings = settings_type(
        str(tmp_path / "settings.ini"), settings_type.Format.IniFormat
    )
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: settings)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QSettings", lambda *_: settings
    )
    for method in ("critical", "information", "warning", "question"):
        monkeypatch.setattr(
            QMessageBox, method, lambda *_: QMessageBox.StandardButton.Cancel
        )
    w = FileBrowserApp()
    yield w
    w.editor_manager.text_editor_modified = False
    if w.controller:
        w.controller.close_disk()
    w.controller = None
    w.close()
    w.deleteLater()
    app.processEvents()


def select_profile(dialog, name):
    for size_index in range(dialog.size_combo.count()):
        dialog.size_combo.setCurrentIndex(size_index)
        index = dialog.format_combo.findData(name)
        if index >= 0:
            dialog.format_combo.setCurrentIndex(index)
            return
    pytest.fail(f"Profile {name} is missing from Create Image")


def make_dialog(window, tmp_path, name, advanced=True):
    dialog = CreateImageDialog(window)
    select_profile(dialog, name)
    dialog.advanced_checkbox.setChecked(advanced)
    dialog.directory_input.setText(str(tmp_path))
    dialog.file_name_input.setText("created.img")
    dialog.volume_label_input.setText("CUSTOM")
    return dialog


def create_from_dialog(window, dialog, monkeypatch):
    errors = []
    window.disk_manager.error_occurred.connect(lambda *args: errors.append(args))
    monkeypatch.setattr("fatfloppy.gui.dialogs.CreateImageDialog", lambda *_: dialog)
    monkeypatch.setattr(dialog, "exec", lambda: 1)
    window.disk_manager.create_disk_image()
    return errors


@pytest.mark.parametrize("advanced", [False, True], ids=["predefined", "advanced"])
@pytest.mark.parametrize(
    "profile_name,fs_type,byte_size",
    [
        ("ibm_5.25_160k", "FAT12", 163840),
        ("cpm_5.25_100k", "CPM", 102400),
        ("hdos_5.25_100k", "HDOS", 102400),
        ("cbm_1541_d64", "CBMDOS", 174848),
        ("cbm_1581_d81", "CBMDOS", 819200),
    ],
)
def test_manager_creates_selected_filesystem(
    window, tmp_path, monkeypatch, profile_name, fs_type, byte_size, advanced
):
    original = copy.deepcopy(FilesystemRegistry.get_all_formats()[profile_name])
    dialog = make_dialog(window, tmp_path, profile_name, advanced)
    errors = create_from_dialog(window, dialog, monkeypatch)
    assert errors == []
    controller = window.controller
    assert controller is not None and controller.filesystem is not None
    assert controller.filesystem.filesystem_type == fs_type
    assert controller.physical_format == original.physical_format
    image = tmp_path / "created.img"
    assert image.stat().st_size == byte_size
    payload = b"USER CUSTOM IMAGE\r\n" * 31
    assert controller.write_file("/NOTE.TXT", payload)
    controller.flush()
    controller.close_disk()
    reopened = DiskController()
    try:
        assert reopened.open_disk(str(image))
        assert reopened.filesystem.filesystem_type == fs_type
        assert reopened.read_file("/NOTE.TXT")[: len(payload)] == payload
    finally:
        reopened.close_disk()
    if advanced:
        # Custom creation must not mutate the selected base profile.
        assert FilesystemRegistry.get_all_formats()[profile_name] == original


@pytest.mark.parametrize("name", ["cbm_1541_d64", "cbm_1581_d81", "hdos_5.25_100k"])
def test_advanced_preserves_full_selected_profile(window, tmp_path, name):
    base = copy.deepcopy(FilesystemRegistry.get_all_formats()[name])
    dialog = make_dialog(window, tmp_path, name)
    info = dialog.get_selection()[1]
    assert info["filesystem_type"] == base.get_filesystem_type()
    assert info["base_profile_name"] == name
    assert info["encoding"] == base.physical_format.track_formats[0].encoding
    assert info["rate"] == base.physical_format.track_formats[0].rate
    profile = window.disk_manager._get_format_profile(info)
    assert profile.physical_format == base.physical_format
    assert profile.filesystem_config == base.filesystem_config
    assert profile.filesystem_config is not base.filesystem_config


def test_custom_profile_retains_explicit_sector_translation():
    c = DiskController()
    base = copy.deepcopy(c.known_formats["dec_rainbow_400k"])
    pf = base.physical_format
    info = {
        "base_profile_name": base.name,
        "filesystem_type": "FAT12",
        "cylinders": pf.cylinders,
        "heads": pf.heads,
        "sectors_per_track": pf.track_formats[0].sectors_per_track,
        "bytes_per_sector": pf.bytes_per_sector,
    }
    custom = c.create_custom_profile(info)
    assert custom.physical_format == base.physical_format
    assert custom.filesystem_config == base.filesystem_config


def test_toggling_advanced_retains_user_values_and_selection_refreshes(
    window, tmp_path
):
    dialog = make_dialog(window, tmp_path, "ibm_5.25_160k")
    dialog.format_widgets["cylinders_spin"].setValue(42)
    dialog.format_widgets["gap3_bytes_spin"].setValue(39)
    dialog.advanced_checkbox.setChecked(False)
    dialog.advanced_checkbox.setChecked(True)
    assert dialog.get_selection()[1]["cylinders"] == 42
    assert dialog.get_selection()[1]["gap3_bytes"] == 39
    select_profile(dialog, "hdos_5.25_100k")
    info = dialog.get_selection()[1]
    assert info["filesystem_type"] == "HDOS"
    assert (
        info["cylinders"],
        info["heads"],
        info["sectors_per_track"],
        info["bytes_per_sector"],
    ) == (40, 1, 10, 256)


@pytest.mark.parametrize(
    "name,fs_type,spt,bps",
    [("ibm_5.25_160k", "FAT12", 8, 512), ("cpm_5.25_100k", "CPM", 10, 256)],
)
def test_manager_honors_changed_capacity(
    window, tmp_path, monkeypatch, name, fs_type, spt, bps
):
    dialog = make_dialog(window, tmp_path, name)
    dialog.format_widgets["cylinders_spin"].setValue(42)
    info = dialog.get_selection()[1]
    errors = create_from_dialog(window, dialog, monkeypatch)
    assert errors == []
    c = window.controller
    assert c.filesystem.filesystem_type == fs_type
    assert c.physical_format.cylinders == 42
    assert c.physical_format.heads == 1
    assert (tmp_path / "created.img").stat().st_size == 42 * spt * bps
    if fs_type == "FAT12":
        # BPB serialized by the real formatter reflects the custom cylinder count.
        raw = (tmp_path / "created.img").read_bytes()
        assert int.from_bytes(raw[19:21], "little") == 42 * spt
    else:
        config = c.active_filesystem_config
        assert config.spt == spt * bps // 128
        assert config.dsm == ((42 - config.off) * config.spt // (1 << config.bsh)) - 1
    data = b"custom geometry payload" * 47
    assert c.write_file("/NOTE.TXT", data)
    c.flush()
    c.close_disk()
    reopened = DiskController()
    try:
        # A custom CP/M DPB is not self describing: retain the explicit selection.
        assert reopened.open_disk(str(tmp_path / "created.img"), format_info=info)
        assert reopened.read_file("/NOTE.TXT")[: len(data)] == data
    finally:
        reopened.close_disk()


@pytest.mark.parametrize("name", ["hdos_5.25_100k", "cbm_1541_d64", "cbm_1581_d81"])
def test_unsupported_custom_shape_reports_error_before_publication(
    window, tmp_path, monkeypatch, name
):
    dialog = make_dialog(window, tmp_path, name)
    dialog.format_widgets["sectors_spin"].setValue(7)
    errors = create_from_dialog(window, dialog, monkeypatch)
    assert errors
    assert not (tmp_path / "created.img").exists()
    assert window.controller is None


def test_changed_track_options_preserve_zones_and_config(window, tmp_path):
    dialog = make_dialog(window, tmp_path, "cbm_1541_d64")
    dialog.format_widgets["gap3_bytes_spin"].setValue(41)
    dialog.format_widgets["rpm_combo"].setCurrentIndex(
        dialog.format_widgets["rpm_combo"].findData(360)
    )
    profile = window.disk_manager._get_format_profile(dialog.get_selection()[1])
    assert profile is not None
    pf = profile.physical_format
    assert pf.rpm == 360
    assert [pf.get_sectors_per_track(c, 0) for c in (0, 17, 24, 30)] == [21, 19, 18, 17]
    assert all(tf.gap3_bytes == 41 for tf in pf.track_formats)
    assert profile.filesystem_config.variant == "1541"
