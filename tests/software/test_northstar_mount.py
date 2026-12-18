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
            driver.usb = object()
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


@pytest.mark.parametrize("suffix", [".NSI", ".img", ".dsk"])
@pytest.mark.parametrize("os_name", ["CPM", "NSDOS"])
def test_export_preserves_every_captured_sector_and_adopts_copy(
    mount, tmp_path, suffix, os_name
):
    raw = _image(0xF0)[0] if os_name == "CPM" else image(sides=2)
    raw[-512:] = bytes(range(256)) * 2  # An unallocated sector on the second side.
    c = mount(raw)
    source = c.driver
    name = c.detect_format()[0]
    target = tmp_path / ("disk" + suffix)
    assert c.export_disk(str(target), "IMG")
    assert not source.initialized
    assert target.read_bytes() == raw == source.image_data
    assert c.driver.driver_type == "IMG" and c.driver.file_path == str(target)
    assert c.detect_format()[0] == name and c.filesystem.filesystem_type == os_name
    assert not c.write_block_reason
    assert c.import_file("/", "LOCAL", b"x" * 128)
    assert target.read_bytes() != raw == source.image_data


def test_unrecognized_capture_exports_only_to_nsi(mount, tmp_path):
    raw = b"?" * 89600
    c = mount(raw, writable=True)
    assert not c.filesystem
    for suffix, kind in [(".dsk", "IMG"), (".img", "IMG"), (".nsi", "IMD")]:
        target = tmp_path / ("disk" + suffix)
        with pytest.raises(ValueError, match=".nsi"):
            c.export_disk(str(target), kind)
        assert not target.exists()
    target = tmp_path / "disk.nsi"
    assert c.export_disk(str(target), "IMG")
    assert not c.filesystem and c.driver.read_only
    assert target.read_bytes() == raw and c.driver.required_copy_suffix == ".nsi"


def test_export_abort_preserves_previous_target_and_drive(mount, monkeypatch, tmp_path):
    raw = image()
    c = mount(raw)
    source = c.driver
    target = tmp_path / "disk.nsi"
    target.write_bytes(b"previous copy")
    progress = []
    assert not c.export_disk(
        str(target),
        "IMG",
        progress_callback=lambda *args: progress.append(args),
        is_cancelled=lambda: bool(progress),
    )
    assert progress and target.read_bytes() == b"previous copy"
    assert c.driver is source and source.initialized

    open_disk = DiskController.open_disk

    def corrupt_copy(candidate, path):
        assert open_disk(candidate, path)
        candidate.driver.image_data[-1] ^= 1
        return True

    monkeypatch.setattr(DiskController, "open_disk", corrupt_copy)
    with pytest.raises(OSError, match="same bytes"):
        c.export_disk(str(target), "IMG")
    assert target.read_bytes() == b"previous copy"
    assert c.driver is source and source.initialized
    assert list(tmp_path.iterdir()) == [target]
