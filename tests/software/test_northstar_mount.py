"""Exercise the mount boundary separately from USB timing and flux conversion."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.northstar import NORTHSTAR_FORMATS, northstar_geometry

from .test_northstar_cpm import _erased_disk, _image
from .test_nsdos_fs import image, slot


@pytest.fixture
def mount(monkeypatch):
    controller = DiskController()

    def open_capture(data, *, writable=False, recording=None):
        if recording is None:
            recording = next(k for k, v in NORTHSTAR_FORMATS.items() if v == len(data))

        def initialize(driver):
            if driver.initialized:
                return
            assert driver.northstar_format == recording
            driver.initialized = True
            driver.measured_rpm = 300
            driver.physical_format = northstar_geometry(NORTHSTAR_FORMATS[recording])
            driver.image_data = bytes(data)
            driver.write_block_reason = "Unverified North Star filesystem"

        monkeypatch.setattr(GreaseweazleDriver, "initialize", initialize)
        opened = controller.open_disk(
            "test",
            "PHYSICAL",
            drive_size="5.25",
            northstar_format=recording,
            allow_physical_writes=writable,
        )
        if not opened:
            raise OSError(controller.last_open_error)
        return controller

    yield open_capture
    controller.close_disk()


@pytest.mark.parametrize("bps,sides", [(256, 1), (512, 1), (512, 2)])
def test_dos_capture_and_default_write_guard(mount, bps, sides):
    raw = image(bps, sides)
    c = mount(raw)
    assert c.filesystem.filesystem_type == "NSDOS"
    assert c.filesystem.disk.driver is c.driver
    start = 349 if sides == 2 else 348
    assert c.read_stored_file("/CHESS/SD") == raw[start * bps : (start + 2) * bps]
    with pytest.raises(PermissionError):
        c.import_file("/", "NEW", b"data")


def test_unconfirmed_and_damaged_captures_never_authorize_writes(mount):
    erased, data = _erased_disk("unique")
    c = mount(erased, writable=True)
    assert c.read_stored_file("/U3:/.DOC") == data
    with pytest.raises(PermissionError, match="marker"):
        c.delete_item("/U3:/.DOC")

    damaged = image()
    damaged[80:96] = slot(b"OTHER", 4, 1, 0x80)
    c = mount(damaged, writable=True)
    with pytest.raises(PermissionError, match="share sectors"):
        c.import_file("/", "GUESS", b"data")

    wrong_size, _ = _image(0x90)
    wrong_size[0x5C] = 0xF0
    c = mount(wrong_size, writable=True)
    assert not c.filesystem and c.write_block_reason
    assert c.disk.inspect_sector(0).data == wrong_size[:512]
    with pytest.raises(OSError):
        mount(wrong_size[:-1], recording="northstar.mfm.ss")


@pytest.mark.parametrize("marker", [0x10, 0x90, 0xB0, 0xF0])
def test_cpm_capture_uses_confirmed_layout(mount, marker):
    raw, data = _image(marker)
    c = mount(raw)
    assert c.filesystem.filesystem_type == "CPM"
    assert c.read_stored_file("/U3:SAMPLE.BIN") == data
    assert c.write_block_reason
    assert c.driver.image_data == raw


def test_cannot_substitute_manual_filesystem_for_capture_detection():
    c = DiskController()
    assert not c.open_disk(
        "test",
        "physical",
        drive_size="5.25",
        northstar_format="northstar.mfm.ss",
        format_info={"format_name": "nsdos_5.25_ssdd"},
        allow_physical_writes=True,
    )
    assert "without a separate filesystem profile" in c.last_open_error
    assert not c.driver
