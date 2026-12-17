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


@pytest.mark.parametrize(
    ("profile", "kind", "original", "alias"),
    [
        ("cbm_1541_d64", "CBM", "/DATA", "DATA,s"),
        ("cbm_1541_d64", "CBM", "/DATA", "DATA,r:10"),
        ("ibm_5.25_160k", "IMG", "/NOTE.TXT", "/NOTE.TXT"),
        ("ibm_5.25_160k", "IMG", "/NOTE.TXT", "note.txt"),
        ("cpm_8_sssd_250k", "IMG", "/U1:NOTE.TXT", "U1:NOTE.TXT"),
        ("hdos_5.25_100k", "IMG", "/NOTE.TXT", "NOTE.TXT."),
        ("rt11_rx50", "IMG", "/NOTE", "NOTE."),
    ],
)
def test_import_checks_actual_entry_before_replacement(
    tmp_path, profile, kind, original, alias
):
    c = DiskController()
    image = tmp_path / "image.bin"
    assert c.format_disk_media(profile, file_path=str(image), disk_type=kind)
    assert c.write_file(original, b"original")
    before = image.read_bytes()
    with pytest.raises((ValueError, FileExistsError)):
        c.import_file("/", alias, b"new")
    assert c.read_file(original).startswith(b"original")
    c.close_disk()
    assert image.read_bytes() == before


def test_failed_single_import_does_not_fall_through_to_batch(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from PyQt6.QtWidgets import QInputDialog, QMessageBox

    c = DiskController()
    assert c.format_disk_media("ibm_5.25_160k", file_path=str(tmp_path / "fs.img"))
    host = tmp_path / "note.txt"
    host.write_bytes(b"data")
    manager = FileManager.__new__(FileManager)
    QObject.__init__(manager)
    manager.parent = SimpleNamespace(controller=c)
    manager.logger = logging.getLogger(__name__)
    failure = MagicMock(side_effect=OSError("Disk full"))
    monkeypatch.setattr(c, "import_file", failure)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_, **_kw: ("NOTE.TXT", True))
    warning = MagicMock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    manager.import_multiple_paths([str(host)], "/", auto_name=False)
    failure.assert_called_once()
    warning.assert_called_once()
    c.close_disk()


def test_batch_reports_missing_sources_and_rejected_names(tmp_path, monkeypatch):
    c = DiskController()
    assert c.format_disk_media("ibm_5.25_160k", file_path=str(tmp_path / "disk.img"))
    try:
        manager = FileManager.__new__(FileManager)
        QObject.__init__(manager)
        manager.parent = SimpleNamespace(controller=c)
        manager.logger = logging.getLogger(__name__)
        statuses, errors = [], []
        manager.operation_complete.connect(statuses.append)
        monkeypatch.setattr(
            "fatfloppy.gui.managers.file_manager.QMessageBox.warning",
            lambda _parent, _title, msg: errors.append(msg),
        )
        sources = [tmp_path / f"{name}.txt" for name in ("lost", "bad", "good")]
        for source in sources[1:]:
            source.write_bytes(b"ok")

        def name_for(name, *_args, **_kwargs):
            if name == "bad.txt":
                raise ValueError("no name available")
            return "GOOD.TXT"

        monkeypatch.setattr(manager, "_generate_unique_83_name", name_for)
        manager.import_multiple_paths(list(map(str, sources)), "/")
        assert statuses == ["Imported 1 item to '/', 2 failed"]
        assert len(errors) == 1 and "lost.txt" in errors[0] and "bad.txt" in errors[0]
        assert c.read_file("/GOOD.TXT") == b"ok"
    finally:
        c.close_disk()
