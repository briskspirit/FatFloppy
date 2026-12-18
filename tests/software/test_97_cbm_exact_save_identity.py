"""Saving a listed CBM name must not reinterpret it as a type command."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtWidgets import QApplication, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.core.filesystems.cbm_fs import unicode_to_petscii
from fatfloppy.gui.main_window import FileBrowserApp

VICTIM = b"unrelated valuable data"
ORIGINAL = b"selected original data"
EDITED = b"selected edited data"
PROFILES = ["cbm_1541_d64", "cbm_1571_d71", "cbm_1581_d81"]


def directory_offset(profile, track=None):
    if profile == "cbm_1581_d81":
        return (((track or 40) - 1) * 40 + 3) * 256
    return (17 * 21 + 1) * 256


def make_image(tmp_path, profile, literal, partition=False):
    path = tmp_path / "image.d81" if profile.endswith("d81") else tmp_path / "image.d64"
    c = DiskController()
    assert c.format_disk_media(profile, file_path=str(path), disk_type="CBM")
    prefix = "/SUB" if partition else ""
    if partition:
        assert c.create_directory("/SUB")
    assert c.write_file(prefix + "/VICTIM", VICTIM)
    assert c.write_file(prefix + "/LITERAL", ORIGINAL)
    c.close_disk()
    raw = bytearray(path.read_bytes())
    offset = directory_offset(profile, 1 if partition else None) + 32
    assert raw[offset + 5 : offset + 21].rstrip(b"\xa0") == b"LITERAL"
    raw[offset + 5 : offset + 21] = unicode_to_petscii(literal).ljust(16, b"\xa0")
    path.write_bytes(raw)
    assert c.open_disk(str(path))
    assert c.filesystem.check()
    return c, path, prefix


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("suffix", ["S", "P", "U", "R", "R:32", "R:0"])
def test_save_literal_suffix_changes_only_exact_existing_name(
    tmp_path, profile, suffix
):
    name = "VICTIM," + suffix
    c, image, prefix = make_image(tmp_path, profile, name)
    try:
        assert c.read_file(prefix + "/" + name) == ORIGINAL
        assert c.save_file_to_image(prefix + "/" + name, EDITED)
        assert c.save_file_to_image(prefix + "/" + name, EDITED + b" again")
    finally:
        c.close_disk()
    reopened = DiskController()
    try:
        assert reopened.open_disk(str(image))
        assert reopened.read_file(prefix + "/" + name) == EDITED + b" again"
        assert reopened.read_file(prefix + "/VICTIM") == VICTIM
        assert {entry["name"] for entry in reopened.list_directory(prefix or "/")} == {
            "VICTIM",
            name,
        }
        assert reopened.filesystem.check()
    finally:
        reopened.close_disk()


def test_exact_save_inside_supported_partition(tmp_path):
    c, image, _ = make_image(tmp_path, PROFILES[2], "VICTIM,S", partition=True)
    try:
        assert c.save_file_to_image("/SUB/VICTIM,S", EDITED)
    finally:
        c.close_disk()
    try:
        assert c.open_disk(str(image))
        assert c.read_file("/SUB/VICTIM,S") == EDITED
        assert c.read_file("/SUB/VICTIM") == VICTIM
        assert c.filesystem.check()
    finally:
        c.close_disk()


def test_explicit_low_level_type_commands_and_new_staged_creation_still_work(tmp_path):
    c, _, _ = make_image(tmp_path, PROFILES[0], "VICTIM,S")
    try:
        assert c.write_file("/VICTIM,s", EDITED)
        assert c.read_file("/VICTIM") == EDITED
        assert c.read_file("/VICTIM,S") == ORIGINAL
        assert c.save_file_to_image("/NEW,u", b"new user file")
        attrs = {e["name"]: e["attributes"] for e in c.list_directory("/")}
        assert attrs == {"VICTIM": "SEQ", "VICTIM,S": "PRG", "NEW": "USR"}
    finally:
        c.close_disk()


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
    for method in ("warning", "critical", "information"):
        monkeypatch.setattr(
            QMessageBox, method, lambda *_: QMessageBox.StandardButton.Ok
        )
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    c, _, _ = make_image(tmp_path, PROFILES[0], "VICTIM,S")
    w = FileBrowserApp()
    w.controller = c
    w.refresh_filesystem_ui()
    yield w
    w.editor_manager.text_editor_modified = False
    if w.controller:
        w.controller.close_disk()
    w.controller = None
    w.close()
    w.deleteLater()
    app.processEvents()


@pytest.mark.parametrize(
    "physical_save", [False, True], ids=["image", "simulated-physical-save"]
)
def test_gui_save_keeps_selected_literal_name(window, monkeypatch, physical_save):
    w = window
    if physical_save:
        # Exercise the threaded Save branch with the existing in-memory image
        # backend. No physical driver is constructed and USB cannot be reached.
        monkeypatch.setattr(w.controller.driver, "driver_category", "physical")
        monkeypatch.setattr(
            "fatfloppy.core.drivers.greaseweazle.open_board",
            lambda *_: pytest.fail("USB access is forbidden"),
        )
    item = next(
        w.file_list.topLevelItem(i)
        for i in range(w.file_list.topLevelItemCount())
        if w.file_list.topLevelItem(i).node.name == "VICTIM,S"
    )
    w.file_list.setCurrentItem(
        item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
    )
    w.view_file_content()
    assert w.text_viewer.toPlainText() == ORIGINAL.decode()
    w.text_viewer.setPlainText(EDITED.decode())
    notifications = []
    w.file_manager.operation_complete.connect(notifications.append)
    assert w.editor_manager.save_file() is True
    assert not w.editor_manager.has_unsaved_changes()
    assert w.controller.read_file("/VICTIM,S") == EDITED
    assert w.controller.read_file("/VICTIM") == VICTIM
    assert "VICTIM,S" in w.text_viewer_dock.windowTitle()
    assert notifications == ["Saved changes to VICTIM,S"]


@pytest.mark.parametrize(
    "address", ["/~CBM/zz", "/~CBM/", "/~CBM/41/42/43", "/~CBM/41", "/~CBM/00"]
)
def test_malformed_or_missing_exact_target_never_falls_back(tmp_path, address):
    c, image, _ = make_image(tmp_path, PROFILES[0], "VICTIM,S")
    before = image.read_bytes()
    try:
        with pytest.raises((ValueError, FileNotFoundError)):
            c.save_file_to_image(address, EDITED)
        assert image.read_bytes() == before
        assert c.read_file("/VICTIM") == VICTIM
        assert c.read_file("/VICTIM,S") == ORIGINAL
    finally:
        c.close_disk()


def test_reserved_namespace_is_not_a_canonical_petscii_name(tmp_path):
    with pytest.raises(ValueError):
        unicode_to_petscii("~CBM")
    c, _, _ = make_image(tmp_path, PROFILES[0], "VICTIM,S")
    try:
        assert c.write_file("/~7eCBM", b"literal tilde name")
        assert c.save_file_to_image("/~7eCBM", b"still the literal name")
        assert c.read_file("/~7eCBM") == b"still the literal name"
    finally:
        c.close_disk()
