"""All image mutations preserve the selected symlink and target permissions."""

import os
import stat
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.core.utils.atomic_io import atomic_write
from fatfloppy.gui.main_window import FileBrowserApp


def symlink(link, target, directory=False):
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError:
        if os.name == "nt":
            pytest.skip("Windows host does not permit creating symlinks")
        raise


def seed(path, driver="IMG", profile="ibm_5.25_160k"):
    c = DiskController()
    try:
        assert c.format_disk_media(profile, file_path=str(path), disk_type=driver)
        assert c.write_file("/KEEP.TXT", b"keep this file")
        assert c.write_file("/REMOVE.TXT", b"remove this file")
    finally:
        c.close_disk()
    path.chmod(0o640)
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize(
    "driver,profile,suffix",
    [
        ("IMG", "ibm_5.25_160k", ".img"),
        ("IMD", "ibm_5.25_160k", ".imd"),
        ("H17", "hdos_5.25_100k", ".h17disk"),
        ("CBM", "cbm_1541_d64", ".d64"),
    ],
)
def test_delete_updates_same_host_target(tmp_path, linked, driver, profile, suffix):
    original = tmp_path / ("original" + suffix)
    mode = seed(original, driver, profile)
    selected = original
    if linked:
        selected = tmp_path / ("alias" + suffix)
        symlink(selected, original.name)
    before = original.read_bytes()
    c = DiskController()
    try:
        assert c.open_disk(str(selected))
        assert c.delete_item("/REMOVE.TXT")
        assert selected.is_symlink() == linked
        assert original.read_bytes() != before
        assert stat.S_IMODE(original.stat().st_mode) == mode
        assert c.driver.file_path == str(selected)
    finally:
        c.close_disk()
    fresh = DiskController()
    try:
        assert fresh.open_disk(str(original))
        assert fresh.read_file("/KEEP.TXT").startswith(b"keep this file")
        assert "REMOVE.TXT" not in {e["name"] for e in fresh.list_directory("/")}
    finally:
        fresh.close_disk()


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("operation", ["delete", "mkdir", "save"])
def test_gui_mutations_preserve_alias(app, tmp_path, monkeypatch, operation):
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
            QMessageBox, method, lambda *_: QMessageBox.StandardButton.Yes
        )
    original = tmp_path / "original.img"
    mode = seed(original)
    selected = tmp_path / "alias.img"
    symlink(selected, original.name)
    before = original.read_bytes()
    window = FileBrowserApp()
    try:
        window.disk_manager.open_disk_image_by_path(str(selected))
        if operation == "mkdir":
            monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("NEWDIR", True))
            window.file_manager.create_directory()
        else:
            item = next(
                window.file_list.topLevelItem(i)
                for i in range(window.file_list.topLevelItemCount())
                if window.file_list.topLevelItem(i).node.name == "REMOVE.TXT"
            )
            window.file_list.setCurrentItem(
                item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
            )
            if operation == "delete":
                window.file_manager.delete_selected_items()
            else:
                window.view_file_content()
                window.text_viewer.setPlainText("edited contents")
                assert window.editor_manager.save_file()
        assert selected.is_symlink()
        assert original.read_bytes() != before
        assert stat.S_IMODE(original.stat().st_mode) == mode
        assert window.controller.driver.file_path == str(selected)
        fresh = DiskController()
        try:
            assert fresh.open_disk(str(original))
            names = {e["name"] for e in fresh.list_directory("/")}
            assert fresh.read_file("/KEEP.TXT") == b"keep this file"
            if operation == "delete":
                assert "REMOVE.TXT" not in names
            elif operation == "mkdir":
                assert "NEWDIR" in names
            else:
                assert fresh.read_file("/REMOVE.TXT") == b"edited contents"
        finally:
            fresh.close_disk()
    finally:
        window.editor_manager.text_editor_modified = False
        if window.controller:
            window.controller.close_disk()
        window.controller = None
        window.close()
        window.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("failure", ["mode", "fsync", "replace"])
def test_failed_atomic_write_retains_alias_mode_and_bytes(
    tmp_path, monkeypatch, failure
):
    original = tmp_path / "original.img"
    original.write_bytes(b"original")
    original.chmod(0o640)
    mode = stat.S_IMODE(original.stat().st_mode)
    alias = tmp_path / "alias.img"
    symlink(alias, original.name)

    def failed(*_args, **_kwargs):
        raise OSError("injected persistence failure")

    with monkeypatch.context() as faults:
        if failure == "mode":
            faults.setattr(Path, "chmod", failed)
        elif failure == "fsync":
            faults.setattr(os, "fsync", failed)
        else:
            faults.setattr(Path, "replace", failed)
        with pytest.raises(OSError, match="injected"):
            atomic_write(str(alias), b"replacement")
    assert alias.is_symlink()
    assert original.read_bytes() == b"original"
    assert stat.S_IMODE(original.stat().st_mode) == mode
    assert {p.name for p in tmp_path.iterdir()} == {original.name, alias.name}
    atomic_write(str(alias), b"replacement")
    assert alias.is_symlink()
    assert original.read_bytes() == b"replacement"
    assert stat.S_IMODE(original.stat().st_mode) == mode


@pytest.mark.parametrize("existing", [False, True])
def test_atomic_write_follows_relative_link_chain(tmp_path, existing):
    folder = tmp_path / "target"
    folder.mkdir()
    original = folder / "disk.img"
    if existing:
        original.write_bytes(b"original")
    middle = tmp_path / "middle.img"
    alias = tmp_path / "alias.img"
    symlink(middle, Path("target") / original.name)
    symlink(alias, middle.name)
    atomic_write(str(alias), b"replacement")
    assert alias.is_symlink() and middle.is_symlink()
    assert original.read_bytes() == b"replacement"
    assert {p.name for p in folder.iterdir()} == {original.name}


def test_atomic_write_rejects_link_cycle_without_replacing_either_link(tmp_path):
    first = tmp_path / "first.img"
    second = tmp_path / "second.img"
    symlink(first, second.name)
    symlink(second, first.name)
    with pytest.raises(OSError):
        atomic_write(str(first), b"new image")
    assert first.is_symlink() and second.is_symlink()
    assert {p.name for p in tmp_path.iterdir()} == {first.name, second.name}


def test_exclusive_write_preserves_dangling_link_and_missing_target(tmp_path):
    alias = tmp_path / "alias.img"
    target = tmp_path / "new.img"
    symlink(alias, target.name)
    with pytest.raises(FileExistsError):
        atomic_write(str(alias), b"new image", replace=False)
    assert alias.is_symlink()
    assert not target.exists()


def test_parent_directory_alias_and_new_file_control(tmp_path):
    folder = tmp_path / "target"
    folder.mkdir()
    alias = tmp_path / "linked-folder"
    symlink(alias, folder.name, directory=True)
    selected = alias / "new.img"
    atomic_write(str(selected), b"new image")
    assert alias.is_symlink()
    assert (folder / selected.name).read_bytes() == b"new image"
    assert {p.name for p in folder.iterdir()} == {selected.name}
