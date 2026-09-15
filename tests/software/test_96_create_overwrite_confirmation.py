"""Creating an image must ask before replacing an existing host entry."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.dialogs import CreateImageDialog
from fatfloppy.gui.main_window import FileBrowserApp

PROFILE = "ibm_5.25_160k"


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
    for method in ("critical", "information", "warning"):
        monkeypatch.setattr(
            QMessageBox, method, lambda *_: QMessageBox.StandardButton.Ok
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


def create_through_dialog(window, target, advanced, monkeypatch):
    dialog = CreateImageDialog(window)
    for size in range(dialog.size_combo.count()):
        dialog.size_combo.setCurrentIndex(size)
        index = dialog.format_combo.findData(PROFILE)
        if index >= 0:
            dialog.format_combo.setCurrentIndex(index)
            break
    assert dialog.format_combo.currentData() == PROFILE
    dialog.directory_input.setText(str(target.parent))
    dialog.file_name_input.setText(target.name)
    dialog.advanced_checkbox.setChecked(advanced)
    monkeypatch.setattr("fatfloppy.gui.dialogs.CreateImageDialog", lambda *_: dialog)
    QTimer.singleShot(0, dialog.accept)
    window.disk_manager.create_disk_image()


def seed(target):
    c = DiskController()
    try:
        assert c.format_disk_media(PROFILE, file_path=str(target), disk_type="IMG")
        assert c.write_file("/KEEP.TXT", b"precious existing data")
    finally:
        c.close_disk()


def assert_blank_image(target):
    c = DiskController()
    try:
        assert c.open_disk(str(target))
        assert c.filesystem.filesystem_type == "FAT12"
        assert c.list_directory("/") == []
    finally:
        c.close_disk()


@pytest.mark.parametrize("advanced", [False, True])
@pytest.mark.parametrize("existing", ["sentinel", "closed_image", "live_image"])
@pytest.mark.parametrize("allow", [False, True])
def test_existing_target_requires_explicit_decision(
    window, tmp_path, monkeypatch, advanced, existing, allow
):
    target = tmp_path / "existing.img"
    if existing == "sentinel":
        target.write_bytes(b"existing host contents")
    else:
        seed(target)
    if existing == "live_image":
        window.disk_manager.open_disk_image_by_path(str(target))
    before = target.read_bytes()
    old_controller = window.controller
    questions = []

    def answer(*args):
        assert target.read_bytes() == before
        assert window.controller is old_controller
        questions.append(args)
        return (
            QMessageBox.StandardButton.Yes if allow else QMessageBox.StandardButton.No
        )

    monkeypatch.setattr(QMessageBox, "question", answer)
    create_through_dialog(window, target, advanced, monkeypatch)

    assert len(questions) == 1
    assert target.name in questions[0][2]
    assert questions[0][-1] == QMessageBox.StandardButton.No
    if allow:
        assert target.read_bytes() != before
        assert_blank_image(target)
        assert window.controller.driver.file_path == str(target)
    else:
        assert target.read_bytes() == before
        assert window.controller is old_controller
        if existing == "live_image":
            assert window.controller.read_file("/KEEP.TXT") == b"precious existing data"


@pytest.mark.parametrize("advanced", [False, True])
def test_fresh_destination_needs_no_overwrite_decision(
    window, tmp_path, monkeypatch, advanced
):
    target = tmp_path / "new.img"
    questions = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args: questions.append(args) or QMessageBox.StandardButton.No,
    )
    create_through_dialog(window, target, advanced, monkeypatch)
    assert questions == []
    assert_blank_image(target)


def test_cancel_preserves_unflushed_live_image(window, tmp_path, monkeypatch):
    target = tmp_path / "live.img"
    seed(target)
    window.disk_manager.open_disk_image_by_path(str(target))
    c = window.controller
    before = target.read_bytes()
    c.disk.write_sector(39, 0, 7, b"P" * 512)
    assert c.driver.dirty
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Cancel
    )
    create_through_dialog(window, target, False, monkeypatch)
    assert target.read_bytes() == before
    assert window.controller is c
    assert c.driver.dirty
    assert c.disk.read_sector(39, 0, 7) == b"P" * 512
    assert c.read_file("/KEEP.TXT") == b"precious existing data"


@pytest.mark.parametrize("dangling", [False, True])
@pytest.mark.parametrize("allow", [False, True])
def test_existing_symlink_requires_decision(
    window, tmp_path, monkeypatch, dangling, allow
):
    original = tmp_path / "original.img"
    if not dangling:
        seed(original)
    target = tmp_path / "alias.img"
    try:
        target.symlink_to(original.name)
    except OSError:
        if os.name == "nt":
            pytest.skip("Windows host does not permit creating symlinks")
        raise
    before = original.read_bytes() if original.exists() else None
    questions = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args: (
            questions.append(args)
            or (
                QMessageBox.StandardButton.Yes
                if allow
                else QMessageBox.StandardButton.No
            )
        ),
    )
    create_through_dialog(window, target, False, monkeypatch)
    assert len(questions) == 1
    assert (original.read_bytes() if original.exists() else None) == before
    if allow:
        assert not target.is_symlink()
        assert_blank_image(target)
    else:
        assert target.is_symlink()
