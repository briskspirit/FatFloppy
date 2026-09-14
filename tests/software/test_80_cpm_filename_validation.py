"""Reject unrepresentable CP/M write paths before changing an image."""

import pytest

from fatfloppy.core.controller import DiskController


@pytest.fixture
def cpm_image(tmp_path):
    controller = DiskController()
    profile = controller.get_format_by_name("cpm_8_sssd_250k")
    image = tmp_path / "names.img"
    image.write_bytes(bytes(profile.physical_format.total_bytes))
    assert controller.open_disk(
        str(image), disk_type="IMG", format_info={"format_name": profile.name}
    )
    assert controller.format_disk_media(profile.name)
    assert controller.write_file("/KEEP.BIN", b"K" * 128)
    yield controller, image, profile
    controller.close_disk()


@pytest.mark.parametrize(
    "name",
    ["/BAD" + chr(code) + ".BIN" for code in [*range(32), 127]]
    + ["/KEEP.BIN\n", "/A/B.BIN", "/A\\B.BIN", "/./KEEP.BIN", "/../KEEP.BIN"],
)
def test_invalid_write_name_preserves_existing_files_and_disk(cpm_image, name):
    controller, image, _profile = cpm_image
    fs = controller.filesystem
    before = image.read_bytes()
    listing = fs.list_directory("/")
    with pytest.raises(ValueError):
        fs.write_file(name, b"N" * 128)
    fs.disk.flush()
    assert image.read_bytes() == before
    assert fs.list_directory("/") == listing
    assert fs.read_file("/KEEP.BIN") == b"K" * 128


@pytest.mark.parametrize("legacy_name", [b"A/B     BIN", b"A\\B     BIN"])
def test_legacy_separator_names_remain_readable_and_deletable(cpm_image, legacy_name):
    controller, image, profile = cpm_image
    fs = controller.filesystem
    directory_start = fs.dpb.off * fs.dpb.spt * 128
    controller.close_disk()
    raw = bytearray(image.read_bytes())
    raw[directory_start + 1 : directory_start + 12] = legacy_name
    image.write_bytes(raw)
    assert controller.open_disk(
        str(image), disk_type="IMG", format_info={"format_name": profile.name}
    )
    fs = controller.filesystem
    name = legacy_name[:8].rstrip().decode("ascii") + ".BIN"
    assert [(entry.name, entry.size) for entry in fs.list_directory("/")] == [
        (name, 128)
    ]
    assert fs.read_file("/" + name) == b"K" * 128
    fs.delete("/" + name)
    assert fs.list_directory("/") == []
