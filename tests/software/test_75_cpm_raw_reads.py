"""CP/M reads and exports preserve all recorded bytes regardless of extension."""

import logging

import pytest
from PyQt6.QtWidgets import QApplication, QMainWindow

from fatfloppy.core.controller import DiskController
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.filesystems.cpm_fs import CPMDiskParameterBlock, CPMFilesystem
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat
from fatfloppy.gui.managers.file_manager import FileManager

EXTENSIONS = ("ASM", "PRN", "BAS", "TXT", "DOC", "HEX", "BIN", "")
# Includes every byte value, an embedded SUB, and trailing SUB record padding.
PAYLOAD = bytes(range(256)) + b"unchanged\x1aafter".ljust(128, b"\x1a")


@pytest.fixture
def raw_disk(tmp_path):
    physical = PhysicalFormat(
        cylinders=40,
        heads=1,
        rpm=300,
        heads_inverted=False,
        bytes_per_sector=128,
        track_formats=[TrackFormat(0, 39, 0, 0, 32, "FM", 250, 1, 128)],
    )
    dpb = CPMDiskParameterBlock(
        spt=32,
        bsh=3,
        blm=7,
        exm=0,
        dsm=155,
        drm=63,
        al0=0xC0,
        off=1,
    )
    raw = bytearray(physical.total_bytes)
    raw[4096:6144] = b"\xe5" * 2048
    expected = {}
    # Install raw directory entries/data without the application serializer.
    for index, extension in enumerate(EXTENSIONS):
        name = "SAMPLE" + ("." + extension if extension else "")
        entry = bytearray(32)
        entry[1:12] = b"SAMPLE  " + extension.encode().ljust(3)
        entry[15] = 3
        entry[16] = index + 2
        raw[4096 + index * 32 : 4128 + index * 32] = entry
        offset = 4096 + (index + 2) * 1024
        raw[offset : offset + len(PAYLOAD)] = PAYLOAD
        expected[name] = PAYLOAD
    image = tmp_path / "bytes.img"
    image.write_bytes(raw)
    driver = IMGImageDriver(str(image))
    disk = Disk(driver)
    disk.set_geometry(physical)
    filesystem = CPMFilesystem(disk, dpb)
    assert filesystem.get_validity_score() >= filesystem.validity_threshold
    controller = DiskController()
    controller.disk, controller.driver, controller.filesystem = disk, driver, filesystem
    yield controller, image, expected
    controller.close_disk()
    assert image.read_bytes() == raw


@pytest.mark.parametrize("extension", EXTENSIONS)
def test_read_preserves_record_bytes_for_every_extension(raw_disk, extension):
    controller, _image, expected = raw_disk
    assert {item["name"] for item in controller.list_directory("/")} == set(expected)
    name = "SAMPLE" + ("." + extension if extension else "")
    assert controller.read_file("/" + name) == expected[name]


def test_gui_export_preserves_all_bytes_and_record_padding(raw_disk, tmp_path):
    app = QApplication.instance() or QApplication([])
    controller, _image, expected = raw_disk
    window = QMainWindow()
    window.controller = controller
    window.logger = logging.getLogger("raw-export")
    manager = FileManager(window)
    errors = []
    manager.error_occurred.connect(lambda *args: errors.append(args))
    try:
        for name, payload in expected.items():
            target = tmp_path / name
            manager._extract_file("/" + name, str(target))
            assert target.read_bytes() == payload
        assert errors == []
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
