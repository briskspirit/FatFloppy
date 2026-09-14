"""Batch import preserves every input when disk filename policies collide."""

import logging
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QObject

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.managers.file_manager import FileManager


@pytest.mark.parametrize("physical", [False, True], ids=["image", "physical-branch"])
@pytest.mark.parametrize(
    "profile,disk_type,filenames,existing_name",
    [
        (
            "ibm_5.25_160k",
            "IMG",
            ["longfilename_one.txt", "longfilename_two.txt", "LONGFILE.txt"],
            "LONGFILE.TXT",
        ),
        (
            "ibm_5.25_160k",
            "IMG",
            ["note.txt", "NOTE.TXT", "Note.txt"],
            "NOTE.TXT",
        ),
        (
            "cbm_1541_d64",
            "CBM",
            ["abcdefghijklmnop-a", "abcdefghijklmnop-b", "ABCDEFGHIJKLMNOP"],
            "ABCDEFGHIJKLMNOP",
        ),
    ],
    ids=["fat-truncation", "fat-case", "cbm-policy"],
)
def test_batch_import_preserves_colliding_inputs(
    tmp_path, physical, profile, disk_type, filenames, existing_name
):
    controller = DiskController()
    assert controller.format_disk_media(
        profile, file_path=str(tmp_path / "disk.img"), disk_type=disk_type
    )
    original_category = controller.driver.driver_category
    try:
        original_payload = b"existing disk file must survive"
        assert controller.write_file("/" + existing_name, original_payload)
        if physical:
            # Exercise the worker operation against an image; never open hardware.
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
        sources = []
        expected_payloads = {original_payload}
        for index, filename in enumerate(filenames):
            # Separate host directories also work on case-insensitive hosts.
            source_dir = tmp_path / str(index)
            source_dir.mkdir()
            source = source_dir / filename
            payload = f"unique payload {index}".encode()
            source.write_bytes(payload)
            sources.append(str(source))
            expected_payloads.add(payload)

        manager.import_multiple_paths(sources, "/", auto_name=True)

        entries = controller.list_directory("/")
        assert len(entries) == len(sources) + 1
        assert len({entry["name"].upper() for entry in entries}) == len(entries)
        assert {
            controller.read_file("/" + entry["name"]) for entry in entries
        } == expected_payloads
        assert controller.read_file("/" + existing_name) == original_payload
        assert statuses == ["Imported 3 items to '/'"]
        assert len(operations) == int(physical)
    finally:
        controller.driver.driver_category = original_category
        controller.close_disk()
