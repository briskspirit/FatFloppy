"""Image and physical import branches create each host directory once."""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QObject

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.managers.file_manager import FileManager


@pytest.mark.parametrize("physical", [False, True], ids=["image", "physical-branch"])
@pytest.mark.parametrize("target", ["/", "/DEST"], ids=["root", "subdirectory"])
def test_directory_import_preserves_hierarchy_and_planned_top_level_names(
    tmp_path, physical, target
):
    controller = DiskController()
    image_path = tmp_path / "disk.img"
    profile = "ibm_5.25_160k"
    assert controller.format_disk_media(
        profile, file_path=str(image_path), disk_type="IMG"
    )
    original_category = controller.driver.driver_category
    try:
        if target != "/":
            assert controller.create_directory(target)
        prefix = "" if target == "/" else target
        # Preserve an existing colliding directory and its contents too.
        assert controller.create_directory(prefix + "/LONGFOLD")
        assert controller.write_file(
            prefix + "/LONGFOLD/KEEP.TXT", b"existing directory"
        )
        expected = {prefix + "/LONGFOLD/KEEP.TXT": b"existing directory"}
        host_paths = []
        for index, dirname in enumerate(["longfolder_one", "longfolder_two"]):
            host = tmp_path / dirname
            (host / "INNER").mkdir(parents=True)
            (host / "EMPTY").mkdir()
            note = f"top-level content {index}".encode()
            leaf = f"nested content {index}".encode()
            (host / "NOTE.TXT").write_bytes(note)
            (host / "INNER" / "LEAF.TXT").write_bytes(leaf)
            host_paths.append(str(host))
            expected[f"{prefix}/LONGF~0{index + 1}/NOTE.TXT"] = note
            expected[f"{prefix}/LONGF~0{index + 1}/INNER/LEAF.TXT"] = leaf

        if physical:
            # Only the GUI branch flag changes: all I/O stays on this temp image.
            controller.driver.driver_category = "physical"
        manager = FileManager.__new__(FileManager)
        QObject.__init__(manager)
        manager.parent = SimpleNamespace(controller=controller)
        manager.logger = logging.getLogger(__name__)
        operations = []

        def run_operation(operation, _title, on_success=None, **_kwargs):
            operations.append(operation)
            result = operation()
            if on_success:
                on_success(result)

        manager.parent._run_threaded_operation = run_operation
        statuses = []
        manager.operation_complete.connect(statuses.append)
        controller.create_directory = MagicMock(wraps=controller.create_directory)

        manager.import_multiple_paths(host_paths, target, auto_name=True)

        assert {
            entry["name"]
            for entry in controller.list_directory(target)
            if entry["name"] not in (".", "..")
        } == {"LONGFOLD", "LONGF~01", "LONGF~02"}
        for index in (1, 2):
            imported = f"{prefix}/LONGF~0{index}"
            assert {
                entry["name"]
                for entry in controller.list_directory(imported)
                if entry["name"] not in (".", "..")
            } == {"NOTE.TXT", "INNER", "EMPTY"}
            assert {
                entry["name"]
                for entry in controller.list_directory(imported + "/EMPTY")
            } <= {".", ".."}
        assert {path: controller.read_file(path) for path in expected} == expected
        # Two top-level directories, each with INNER and EMPTY, created once.
        created = [call.args[0] for call in controller.create_directory.call_args_list]
        assert len(created) == len(set(created)) == 6
        assert statuses[-1] == f"Imported 2 items to '{target}'"
        assert len(operations) == int(physical)

        # Verify the resulting structure survives a fresh image open.
        controller.driver.driver_category = original_category
        controller.close_disk()
        assert controller.open_disk(
            str(image_path), disk_type="IMG", format_info={"format_name": profile}
        )
        assert {path: controller.read_file(path) for path in expected} == expected
    finally:
        if controller.driver:
            controller.driver.driver_category = original_category
        controller.close_disk()


def test_nested_import_failure_discards_whole_directory(tmp_path):
    c = DiskController()
    image = tmp_path / "disk.img"
    assert c.format_disk_media("ibm_5.25_160k", file_path=str(image))
    assert c.write_file("/KEEP", b"unrelated")
    before = image.read_bytes()
    tree = tmp_path / "tree"
    nested = tree / "nested"
    nested.mkdir(parents=True)
    (tree / "first").write_bytes(b"first file fits")
    (nested / "last").write_bytes(b"x" * 200000)
    with pytest.raises(OSError):
        c.import_directory(tree, "/TREE")
    assert [item["name"] for item in c.list_directory()] == ["KEEP"]
    c.close_disk()
    assert image.read_bytes() == before
