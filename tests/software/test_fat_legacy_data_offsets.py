"""Exercise the actual data area on FAT volumes without a boot parameter block."""

import hashlib
from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.filesystems.fat12_fs import FATFilesystem

RES = Path(__file__).parents[1] / "resources"


@pytest.mark.parametrize(
    "filename,first_sector,command_hash",
    [
        (
            "nobpb_fat12/msdos125_compaq_320k.img",
            10,
            "0af288bee46707849a05441d3dd98872498d324c63d58801d58dfebc4d12ea37",
        ),
        (
            "nobpb_fat12/msdos200_scp_8inch.imd",
            30,
            "1f40cf48dcfa7c5fd874f8387955e8ab311db220fe0f6010e21e91bcdf17e5bf",
        ),
        (
            "dos86/86dos_110_scp.imd",
            80,
            "0fe492d4ce9a307cc949472d5e1b7f0d0ceed1b648c70773e5798eb4f21e1d52",
        ),
    ],
)
def test_inferred_layout_matches_bootstrap_data_offset(
    filename, first_sector, command_hash
):
    controller = DiskController()
    try:
        assert controller.open_disk(str(RES / filename))
        # Force inference even when the container has a matching named profile.
        fs = FATFilesystem(controller.disk)
        assert fs.get_validity_score() >= fs.validity_threshold
        assert (
            fs.data_area_start_offset == first_sector * fs.boot_sector.bytes_per_sector
        )
        assert hashlib.sha256(fs.read_file("/COMMAND.COM")).hexdigest() == command_hash
        if first_sector == 30:
            assert fs.read_file("/CONFIG.SYS") == b"DEVICE = HDISK.DEV\r\n"
            assert fs.read_file("/BIN/FIND.EXE").startswith(b"MZ")
    finally:
        controller.close_disk()


@pytest.mark.parametrize(
    "filename,driver",
    [
        ("nobpb_fat12/msdos125_compaq_320k.img", "IMD"),
        ("nobpb_fat12/msdos200_scp_8inch.imd", "IMG"),
        ("dos86/86dos_110_scp.imd", "IMG"),
        ("dos86/86dos_114_scp.imd", "IMG"),
    ],
)
def test_converted_image_keeps_every_file_before_and_after_an_add(
    tmp_path, filename, driver
):
    source = RES / filename
    target = tmp_path / ("converted." + driver.lower())

    def snapshot(controller, path="/"):
        files = {}
        for item in controller.list_directory(path):
            name = path + item["name"]
            if item["is_dir"]:
                files.update(snapshot(controller, name + "/"))
            else:
                files[name] = controller.read_file(name)
        return files

    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        expected = snapshot(controller)
        if "86dos" in filename:
            assert b"COMMAND v. 1.10" in expected["/COMMAND.COM"]
        else:
            executables = [
                data for name, data in expected.items() if name.endswith(".EXE")
            ]
            assert executables and all(data.startswith(b"MZ") for data in executables)
        assert controller.export_disk(str(target), driver)
        controller.close_disk()

        assert controller.open_disk(str(target))
        assert snapshot(controller) == expected
        expected["/NEW.TXT"] = b"B" * 512
        assert controller.save_file_to_image("/NEW.TXT", expected["/NEW.TXT"])
        controller.close_disk()

        assert controller.open_disk(str(target))
        assert snapshot(controller) == expected
    finally:
        controller.close_disk()


def test_unknown_layout_does_not_pick_first_plausible_root_length(monkeypatch):
    controller = DiskController()
    try:
        assert controller.open_disk(
            str(RES / "nobpb_fat12" / "msdos125_compaq_320k.img")
        )
        fs = FATFilesystem(controller.disk)
        # Without a matching profile, several directory lengths satisfy all
        # chain and file-size checks. None of those guesses is safe for edits.
        monkeypatch.setattr(FATFilesystem, "get_format_definitions", lambda: {})
        assert fs._try_synthesize_nobpb_bpb() is None
    finally:
        controller.close_disk()


def test_scp_double_sided_8inch_media_uses_six_root_sectors(tmp_path):
    """The SCP MS-DOS 2.00 bootstrap loads physical sector 12 (LBA 11)."""
    target = tmp_path / "scp.img"
    raw = bytearray(77 * 2 * 8 * 1024)
    for sector in (1, 3):
        raw[sector * 1024 : sector * 1024 + 5] = b"\xf8\xff\xff\xff\x0f"
    offset = 5 * 1024
    raw[offset : offset + 11] = b"COMMAND COM"
    raw[offset + 26] = 2
    raw[offset + 28] = 4
    raw[11 * 1024 : 11 * 1024 + 4] = b"test"
    target.write_bytes(raw)
    controller = DiskController()
    try:
        assert controller.open_disk(str(target))
        assert isinstance(controller.filesystem, FATFilesystem)
        assert controller.active_filesystem_config.media_descriptor == 0xF8
        assert controller.active_filesystem_config.root_entries == 192
        assert controller.read_file("/COMMAND.COM") == b"test"
    finally:
        controller.close_disk()
