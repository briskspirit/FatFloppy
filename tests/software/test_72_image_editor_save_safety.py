"""Failed editor image saves cannot leave mutations for a later Close to flush."""

import copy
import importlib
import os
import stat
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6 import QtCore  # noqa: E402
from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMainWindow, QMessageBox  # noqa: E402

from fatfloppy.core.controller import DiskController  # noqa: E402
from fatfloppy.gui.main_window import FileBrowserApp  # noqa: E402
from fatfloppy.gui.managers.file_manager import FileManager  # noqa: E402

CASES = [
    ("IMG", "ibm_5.25_160k", ".img"),
    ("IMG", "hdos_5.25_100k", ".h8d"),
    ("IMG", "cpm_8_sssd_250k", ".img"),
    ("IMD", "ibm_5.25_160k", ".imd"),
    ("IMD", "cpm_8_sssd_250k", ".imd"),
    ("H17", "hdos_5.25_100k", ".h17disk"),
    ("H17", "cpm_5.25_100k", ".h17disk"),
    ("MITS_DSK", "cpm_5.25_mits_mini_70k", ".dsk"),
    ("CBM", "cbm_1541_d64", ".d64"),
    ("IMG", "rt11_rx50", ".img"),
    ("IMD", "rt11_rx01", ".imd"),
]
ORIGINAL = b"original"
REPLACEMENT = b"new contents" * 128


def _create(tmp_path, driver="IMG", profile="ibm_5.25_160k", suffix=".img"):
    controller = DiskController()
    path = tmp_path / f"edit{suffix}"
    assert controller.format_disk_media(
        profile, file_path=str(path), disk_type=driver, volume_label="EDITOR"
    )
    assert controller.write_file("/NOTE.TXT", ORIGINAL)
    assert controller.write_file("/OTHER.TXT", b"unrelated")
    path.chmod(0o640)
    return controller, path


def _contents(controller):
    return {
        item["name"]: controller.read_file("/" + item["name"])
        for item in controller.list_directory("/")
    }


def _state(controller):
    return (
        controller.driver,
        controller.disk,
        controller.filesystem,
        controller.physical_format,
        controller.active_filesystem_config,
    )


@pytest.fixture(
    params=CASES, ids=[f"{driver}-{profile}" for driver, profile, _ in CASES]
)
def image_controller(request, tmp_path):
    controller, path = _create(tmp_path, *request.param)
    yield controller, path
    controller.close_disk()


@pytest.mark.parametrize("failed_flush", [1, 2])
def test_failed_image_save_preserves_open_state_and_bytes(
    image_controller, failed_flush
):
    controller, path = image_controller
    before = path.read_bytes()
    contents = _contents(controller)
    state = _state(controller)
    module = importlib.import_module(type(controller.driver).__module__)
    original_atomic = module.atomic_write
    calls = []

    def fail_atomic(target, data):
        calls.append(target)
        if len(calls) == failed_flush:
            raise OSError("injected image persistence failure")
        original_atomic(target, data)

    with (
        patch.object(module, "atomic_write", side_effect=fail_atomic),
        pytest.raises(OSError),
    ):
        controller.save_file_to_image("/NOTE.TXT", REPLACEMENT)

    assert len(calls) == failed_flush
    assert all(Path(target) != path for target in calls)
    assert all(old is current for old, current in zip(state, _state(controller)))
    assert _contents(controller) == contents
    assert not controller.driver.dirty
    assert path.read_bytes() == before
    assert sorted(item.name for item in path.parent.iterdir()) == [path.name]
    controller.close_disk()
    assert path.read_bytes() == before


def test_successful_image_save_adopts_connected_state_and_preserves_metadata(
    image_controller,
):
    controller, path = image_controller
    old_driver = controller.driver
    profile = controller._cached_format_name
    physical = copy.deepcopy(controller.physical_format)
    config = copy.deepcopy(controller.active_filesystem_config)
    metadata = {
        name: copy.deepcopy(getattr(old_driver, name))
        for name in (
            "comment",
            "imd_version",
            "creation_date",
            "metadata",
            "file_version",
        )
        if hasattr(old_driver, name)
    }
    original_mode = stat.S_IMODE(path.stat().st_mode)
    before = _contents(controller)

    assert controller.save_file_to_image("/NOTE.TXT", REPLACEMENT) is True

    assert controller.driver is not old_driver
    assert controller.driver.file_path == str(path)
    assert controller.disk.driver is controller.driver
    assert controller.filesystem.disk is controller.disk
    assert controller.physical_format == physical
    assert controller.active_filesystem_config == config
    assert controller._cached_format_name == profile
    assert not controller.driver.dirty
    assert stat.S_IMODE(path.stat().st_mode) == original_mode
    assert {name: getattr(controller.driver, name) for name in metadata} == metadata
    after = _contents(controller)
    assert after == {**before, "NOTE.TXT": REPLACEMENT}
    driver_type = controller.driver.driver_type
    controller.close_disk()
    assert controller.open_disk(
        str(path),
        driver_type,
        format_info={"physical_format": physical, "filesystem_config": config},
    )
    assert _contents(controller) == after


@pytest.mark.parametrize(
    "failure", ["false", "unexpected", "publish", "permissions", "final_flush"]
)
def test_failed_fat_save_preserves_preexisting_pending_state(tmp_path, failure):
    controller, path = _create(tmp_path)
    try:
        # A complete, valid unsaved file already exists in the driver's buffer.
        with patch.object(type(controller.driver), "flush", return_value=None):
            controller.write_file("/PENDING.TXT", b"pending unrelated edit")
        assert controller.driver.dirty
        before_disk = path.read_bytes()
        before_buffer = bytes(controller.driver.image_data)
        contents = _contents(controller)
        state = _state(controller)
        original_write = controller.write_file

        def mutate_then_fail(name, data):
            assert original_write(name, data)
            if failure == "false":
                return False
            raise RuntimeError("unexpected error after filesystem mutation")

        original_replace = Path.replace

        def fail_publish(source, target):
            if Path(target) == path:
                raise OSError("injected final publication failure")
            return original_replace(source, target)

        if failure in ("false", "unexpected"):
            context = patch.object(
                controller, "write_file", side_effect=mutate_then_fail
            )
        elif failure == "publish":
            context = patch.object(Path, "replace", fail_publish)
        elif failure == "permissions":
            context = patch(
                "fatfloppy.core.controller.shutil.copymode",
                side_effect=OSError("permissions"),
            )
        else:
            module = importlib.import_module(type(controller.driver).__module__)
            atomic = module.atomic_write
            flushes = 0

            def fail_final(target, data):
                nonlocal flushes
                flushes += 1
                # Staged FAT replacement now commits data and FAT together.
                if flushes == 2:
                    raise OSError("injected final FAT flush failure")
                atomic(target, data)

            context = patch.object(module, "atomic_write", side_effect=fail_final)

        with context:
            if failure == "false":
                assert controller.save_file_to_image("/NOTE.TXT", REPLACEMENT) is False
            else:
                with pytest.raises((OSError, RuntimeError)):
                    controller.save_file_to_image("/NOTE.TXT", REPLACEMENT)
        assert all(old is current for old, current in zip(state, _state(controller)))
        assert path.read_bytes() == before_disk
        assert bytes(controller.driver.image_data) == before_buffer
        assert controller.driver.dirty
        assert _contents(controller) == contents
        # Retry persists both the editor save and the preexisting pending file.
        assert controller.save_file_to_image("/NOTE.TXT", REPLACEMENT)
        assert _contents(controller) == {**contents, "NOTE.TXT": REPLACEMENT}
    finally:
        controller.close_disk()


@pytest.fixture(scope="session")
def qapp():
    # Keep Qt alive through later QObject-only test modules, whose objects
    # would otherwise be destroyed if collection triggers application cleanup.
    return QApplication.instance() or QApplication([])


def test_source_symlink_survives_failed_save_and_successful_retry(tmp_path):
    controller, path = _create(tmp_path)
    alias = tmp_path / "alias.img"
    try:
        try:
            alias.symlink_to(path.name)
        except OSError:
            if os.name == "nt":
                pytest.skip("Windows host does not permit creating symlinks")
            raise
        controller.driver.file_path = str(alias)
        original = path.read_bytes()
        state = _state(controller)
        with (
            patch(
                "fatfloppy.core.drivers.img.atomic_write",
                side_effect=OSError("disk full"),
            ),
            pytest.raises(OSError),
        ):
            controller.save_file_to_image("/NOTE.TXT", REPLACEMENT)
        assert alias.is_symlink()
        assert path.read_bytes() == alias.read_bytes() == original
        assert all(old is current for old, current in zip(state, _state(controller)))
        assert controller.driver.file_path == str(alias)
        assert controller.save_file_to_image("/NOTE.TXT", REPLACEMENT)
        assert alias.is_symlink()
        assert path.read_bytes() == alias.read_bytes() != original
        assert controller.driver.file_path == str(alias)
        assert controller.read_file("/NOTE.TXT") == REPLACEMENT
    finally:
        controller.close_disk()


def test_gui_failed_import_replacement_keeps_existing_file(qapp, tmp_path):
    parent = QMainWindow()
    controller, path = _create(tmp_path)
    parent.controller = controller
    parent.logger = controller.logger
    manager = FileManager(parent)
    host_file = tmp_path / "replacement.txt"
    host_file.write_bytes(REPLACEMENT)
    before = path.read_bytes()
    try:
        with (
            patch(
                "fatfloppy.core.drivers.img.atomic_write",
                side_effect=OSError("disk full"),
            ),
            pytest.raises(OSError),
        ):
            manager._add_file_to_disk(str(host_file), "NOTE.TXT", "/")
        assert _contents(controller) == {
            "NOTE.TXT": ORIGINAL,
            "OTHER.TXT": b"unrelated",
        }
        controller.close_disk()
        assert path.read_bytes() == before
    finally:
        controller.close_disk()
        parent.deleteLater()
        qapp.processEvents()


def test_gui_failed_save_then_discard_and_close_keeps_original(
    qapp, tmp_path, monkeypatch
):
    def settings(*_args):
        return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)

    monkeypatch.setattr(QtCore, "QSettings", settings)
    monkeypatch.setattr("fatfloppy.gui.managers.settings_manager.QSettings", settings)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args: None)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes
    )
    window = FileBrowserApp()
    controller, path = _create(tmp_path)
    window.controller = controller
    window.editor_manager._load_text_editor("/NOTE.TXT", "NOTE.TXT", ORIGINAL)
    try:
        before = path.read_bytes()
        window.text_viewer.setPlainText("edit the user will discard")
        with patch(
            "fatfloppy.core.drivers.img.atomic_write", side_effect=OSError("disk full")
        ):
            assert window.save_file() is False
        assert path.read_bytes() == before
        window.discard_changes()
        assert window.text_viewer.toPlainText() == "original"
        assert not window.editor_manager.has_unsaved_changes()
        window.close()
        verifier = DiskController()
        try:
            assert verifier.open_disk(str(path))
            assert verifier.read_file("/NOTE.TXT") == ORIGINAL
            assert _contents(verifier) == {
                "NOTE.TXT": ORIGINAL,
                "OTHER.TXT": b"unrelated",
            }
        finally:
            verifier.close_disk()
    finally:
        window.editor_manager.text_editor_modified = False
        controller.close_disk()
        window.controller = None
        window.close()
        window.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("action", ["mkdir", "delete", "recursive"])
@pytest.mark.parametrize("failure", ["intermediate", "publish"])
def test_failed_directory_operation_never_commits_on_close(
    tmp_path, action, failure, monkeypatch
):
    c, path = _create(tmp_path)
    assert c.create_directory("/DIR")
    assert c.write_file("/DIR/CHILD", b"child")
    before = path.read_bytes()
    state = _state(c)
    original = Path.replace

    def replace(src, dest):
        if dest == path and failure == "publish":
            raise OSError("publication failed")
        return original(src, dest)

    def fail(*_args):
        assert _state(c) == state
        raise OSError("intermediate failure")

    with monkeypatch.context() as m:
        m.setattr(Path, "replace", replace)
        if failure == "intermediate":
            m.setattr(type(c.filesystem), "_commit_fat", fail)
        if action == "recursive" and failure == "intermediate":
            assert not c.delete_item_recursive("/DIR")
        else:
            with pytest.raises(OSError):
                if action == "mkdir":
                    c.create_directory("/NEW")
                elif action == "delete":
                    c.delete_item("/NOTE.TXT")
                else:
                    c.delete_item_recursive("/DIR")
    assert not c.driver.dirty and _state(c) == state
    assert c.read_file("/DIR/CHILD") == b"child"
    c.close_disk()
    assert path.read_bytes() == before
    assert c.open_disk(str(path))
    assert c.read_file("/NOTE.TXT") == ORIGINAL
    assert c.read_file("/DIR/CHILD") == b"child"
    assert "NEW" not in _contents(c)
    c.close_disk()


def test_mount_visible_during_transaction_stays_committed(tmp_path, monkeypatch):
    c, path = _create(tmp_path)
    original = c.write_file
    before = path.read_bytes()

    def observe(name, data):
        assert original(name, data)
        assert c.read_file(name) == ORIGINAL
        assert path.read_bytes() == before
        return True

    monkeypatch.setattr(c, "write_file", observe)
    assert c.save_file_to_image("/NOTE.TXT", REPLACEMENT)
    assert c.read_file("/NOTE.TXT") == REPLACEMENT
    c.close_disk()


@pytest.mark.parametrize("mutation", ["save", "delete", "mkdir", "direct"])
def test_stale_session_cannot_erase_other_writers(tmp_path, mutation):
    first, path = _create(tmp_path)
    stale = DiskController()
    assert stale.open_disk(str(path))
    assert first.save_file_to_image("/WINNER", b"new data")
    expected = path.read_bytes()
    with pytest.raises(OSError, match="changed outside"):
        if mutation == "save":
            stale.save_file_to_image("/NOTE.TXT", b"stale")
        elif mutation == "delete":
            stale.delete_item("/NOTE.TXT")
        elif mutation == "mkdir":
            stale.create_directory("/OTHER")
        else:
            stale.write_file("/LATE", b"stale")
    first.close_disk()
    stale.close_disk()
    assert path.read_bytes() == expected


def test_detect_change_during_staged_mutation(tmp_path, monkeypatch):
    c, path = _create(tmp_path)
    another = DiskController()
    assert another.open_disk(str(path))
    original = c.write_file

    def interleave(name, data):
        assert original(name, data)
        assert another.save_file_to_image("/EXTERNAL", b"other")
        return True

    monkeypatch.setattr(c, "write_file", interleave)
    with pytest.raises(OSError, match="changed outside"):
        c.save_file_to_image("/NOTE.TXT", b"late")
    c.close_disk()
    another.close_disk()
    assert c.open_disk(str(path))
    assert c.read_file("/EXTERNAL") == b"other"
    assert c.read_file("/NOTE.TXT") == ORIGINAL
    c.close_disk()


def test_interleaved_same_controller_save_cannot_erase_committed_edit(
    tmp_path, monkeypatch
):
    from contextvars import Context

    c, path = _create(tmp_path)
    original = c.write_file

    def overlapping(name, data):
        assert original(name, data)
        assert Context().run(c.import_file, "/", "OTHER2", b"winner")
        return True

    monkeypatch.setattr(c, "write_file", overlapping)
    with pytest.raises(OSError, match="active image changed"):
        c.save_file_to_image("/NOTE.TXT", b"late")
    c.close_disk()
    assert c.open_disk(str(path))
    assert c.read_file("/OTHER2") == b"winner"
    assert c.read_file("/NOTE.TXT") == ORIGINAL
    c.close_disk()
