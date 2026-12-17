"""Image creation/export must publish complete output without losing old files."""

from pathlib import Path
from unittest.mock import patch

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.img import IMGImageDriver


@pytest.fixture
def source(tmp_path):
    controller = DiskController()
    path = tmp_path / "source.img"
    assert controller.format_disk_media("ibm_5.25_160k", file_path=str(path))
    controller.write_file("/KEEP.TXT", b"source content")
    yield controller, path
    controller.close_disk()


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("existing", [False, True])
def test_failed_copy_preserves_target_and_open_source(
    source, tmp_path, partial, existing
):
    controller, path = source
    target = tmp_path / "target.img"
    if existing:
        target.write_bytes(b"precious target")
    driver = controller.driver
    before = path.read_bytes()

    def failed_copy(_source, destination):
        if partial:
            Path(destination).write_bytes(b"partial copy")
        raise OSError("copy failed")

    with patch("shutil.copy2", side_effect=failed_copy), pytest.raises(OSError):
        controller.export_disk(str(target), "IMG")

    if existing:
        assert target.read_bytes() == b"precious target"
    else:
        assert not target.exists()
    assert path.read_bytes() == before
    assert controller.driver is driver
    assert controller.read_file("/KEEP.TXT") == b"source content"


@pytest.mark.parametrize(
    "failure", ["create", "initialize", "format", "flush", "publish"]
)
@pytest.mark.parametrize("existing", [False, True])
def test_failed_creation_preserves_target(source, tmp_path, failure, existing):
    controller, _ = source
    target = tmp_path / "target.img"
    if existing:
        target.write_bytes(b"precious target")
    driver = controller.driver
    fault = {
        "create": "fatfloppy.core.controller.DriverFactory.create",
        "initialize": "fatfloppy.core.drivers.img.IMGImageDriver.initialize_new_image",
        "format": "fatfloppy.core.controller.DiskController._execute_format",
        "flush": "fatfloppy.core.drivers.img.atomic_write",
        "publish": "pathlib.Path.replace",
    }[failure]
    original_replace = Path.replace

    def fail_publish(staged, destination):
        if Path(destination) == target:
            raise OSError("injected publish failure")
        return original_replace(staged, destination)

    injected = fail_publish if failure == "publish" else OSError("injected failure")
    with patch(fault, side_effect=injected, autospec=True):
        assert not controller._format_new_image(
            str(target), "ibm_5.25_160k", "NO NAME", "IMG"
        )
    if existing:
        assert target.read_bytes() == b"precious target"
    else:
        assert not target.exists()
    assert controller.driver is driver
    assert controller.read_file("/KEEP.TXT") == b"source content"


@pytest.mark.parametrize("disk_type", ["IMG", "IMD"])
@pytest.mark.parametrize("alias", ["same", "symlink", "hardlink"])
def test_export_rejects_source_aliases(source, tmp_path, disk_type, alias):
    controller, path = source
    target = path if alias == "same" else tmp_path / "alias.img"
    if alias == "symlink":
        target.symlink_to(path)
    elif alias == "hardlink":
        # Path.hardlink_to is unavailable on the supported Python 3.9.
        import os

        os.link(path, target)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="source"):
        controller.export_disk(str(target), disk_type)
    assert path.read_bytes() == before
    assert controller.read_file("/KEEP.TXT") == b"source content"


@pytest.mark.parametrize("disk_type", ["IMG", "IMD"])
def test_successful_export_replaces_and_uses_target(source, tmp_path, disk_type):
    controller, path = source
    target = tmp_path / ("target." + disk_type.lower())
    target.write_bytes(b"old target")
    before = path.read_bytes()
    assert controller.export_disk(str(target), disk_type)
    assert controller.driver.file_path == str(target)
    assert controller.read_file("/KEEP.TXT") == b"source content"
    controller.write_file("/NEW.TXT", b"new target content")
    controller.close_disk()
    assert path.read_bytes() == before
    assert controller.open_disk(str(target), disk_type=disk_type)
    assert controller.read_file("/NEW.TXT") == b"new target content"


def test_failed_conversion_preserves_existing_target(source, tmp_path):
    controller, _ = source
    target = tmp_path / "target.imd"
    target.write_bytes(b"precious target")
    with (
        patch("fatfloppy.core.drivers.imd.atomic_write", side_effect=OSError("full")),
        pytest.raises(OSError),
    ):
        controller.export_disk(str(target), "IMD")
    assert target.read_bytes() == b"precious target"
    assert controller.read_file("/KEEP.TXT") == b"source content"


def test_failed_format_result_preserves_existing_target(source, tmp_path):
    controller, _ = source
    target = tmp_path / "target.img"
    target.write_bytes(b"precious target")
    with patch.object(DiskController, "_execute_format", return_value=False):
        assert not controller._format_new_image(
            str(target), "ibm_5.25_160k", "NO NAME", "IMG"
        )
    assert target.read_bytes() == b"precious target"


def test_creation_replaces_target_and_retains_correct_write_destination(tmp_path):
    controller = DiskController()
    target = tmp_path / "target.img"
    target.write_bytes(b"old target")
    assert controller.format_disk_media("ibm_5.25_160k", file_path=str(target))
    assert isinstance(controller.driver, IMGImageDriver)
    assert controller.driver.file_path == str(target)
    controller.write_file("/NEW.TXT", b"new image")
    controller.close_disk()
    assert controller.open_disk(str(target))
    assert controller.read_file("/NEW.TXT") == b"new image"
    controller.close_disk()


@pytest.mark.parametrize("disk_type", ["IMG", "IMD"])
def test_failed_export_publish_preserves_source_and_target(source, tmp_path, disk_type):
    controller, path = source
    target = tmp_path / "target.img"
    target.write_bytes(b"precious target")
    driver = controller.driver
    original_replace = Path.replace

    def fail_publish(staged, destination):
        if Path(destination) == target:
            raise PermissionError("publish failed")
        return original_replace(staged, destination)

    with (
        patch.object(Path, "replace", autospec=True, side_effect=fail_publish),
        pytest.raises(OSError),
    ):
        controller.export_disk(str(target), disk_type)
    assert target.read_bytes() == b"precious target"
    assert controller.driver is driver
    assert controller.read_file("/KEEP.TXT") == b"source content"
    assert controller.driver.file_path == str(path)


@pytest.mark.parametrize("fault", ["sectors", "filesystem"])
def test_subtle_conversion_mismatch_aborts_before_publication(source, tmp_path, fault):
    controller, path = source
    before = path.read_bytes()
    target = tmp_path / "target.imd"
    target.write_bytes(b"precious")
    if fault == "sectors":
        from fatfloppy.core.drivers.imd import IMDImageDriver

        original = IMDImageDriver.write_sector

        def corrupt(driver, c, h, s, data):
            if (c, h, s) == (30, 0, 1):
                data = bytes([data[0] ^ 1]) + data[1:]
            original(driver, c, h, s, data)

        context = patch.object(IMDImageDriver, "write_sector", corrupt)
    else:
        context = patch(
            "fatfloppy.core.image_verification.inventory",
            side_effect=[{"name": b"X"}, {"name": b"Y"}],
        )
    with context, pytest.raises(OSError, match="differ|reopen"):
        controller.export_disk(str(target), "IMD")
    assert target.read_bytes() == b"precious"
    assert path.read_bytes() == before
    assert controller.read_file("/KEEP.TXT") == b"source content"
