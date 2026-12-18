"""North Star CP/M sector-order checks independent of FatFloppy's DPB code.

Lifeboat CP/M2 on North Star Disk (pp. 19, 21) gives the FORMAT bytes
and skip table. NSI images from the single-density 2.2b BIOS and the
double-density Horizon archive were also used to verify these offsets.
https://deramp.com/downloads/north_star/software/manuals/Lifeboat%20CPM%2022.pdf
https://deramp.com/downloads/north_star/horizon/single_density_controller/disk_images/cpm/BIOS.ASM
"""

from dataclasses import replace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.filesystems.cpm_fs import CPMFilesystem

# Raw image size, directory sectors in CP/M order, block number, physical
# sectors of that block. Block 82 straddles the side change on a quad disk.
LAYOUTS = {
    0x10: (89_600, list(range(30, 38)), 2, [38, 39, 40, 41]),
    0x90: (179_200, [20, 25, 21, 26], 2, [22, 27]),
    0xB0: (179_200, [20, 25, 21, 26], 2, [24, 29, 30, 35]),
    0xF0: (358_400, [20, 25, 21, 26], 82, [344, 349, 350, 355]),
}


@pytest.fixture
def controller():
    controller = DiskController()
    yield controller
    controller.close_disk()


def _image(marker):
    size, directory, block, sectors = LAYOUTS[marker]
    bps = 256 if marker == 0x10 else 512
    image = bytearray(size)
    image[: 4 * bps] = b" " * (4 * bps)
    image[0x50:0x60] = b"FORMAT  " + bytes(4) + bytes([marker, 0, 32, 0])
    for lba in directory:
        image[lba * bps : (lba + 1) * bps] = b"\xe5" * bps

    # Put a file in the final directory slot. Different bytes in every
    # record expose a misplaced sector even if a directory still looks OK.
    records = len(sectors) * bps // 128 - 1
    end = (directory[-1] + 1) * bps
    image[end - 32 : end] = (
        b"\x03SAMPLE  BIN" + bytes([0, 0, 0, records, block]) + bytes(15)
    )
    data = b"".join(bytes([n + 1]) * 128 for n in range(records))
    padded = data + b"!" * 128
    for n, lba in enumerate(sectors):
        image[lba * bps : (lba + 1) * bps] = padded[n * bps : (n + 1) * bps]
    return image, data


@pytest.mark.parametrize(
    "marker,variant,dsm",
    [
        (0x10, "sssd", 79),
        (0x90, "ssdd_1k", 164),
        (0xB0, "ssdd_2k", 81),
        (0xF0, "dsdd", 169),
    ],
)
def test_northstar_cpm_file_bytes_and_map(controller, tmp_path, marker, variant, dsm):
    image, data = _image(marker)
    if marker == 0x90:
        # A Lifeboat compatibility catalog also lists native-looking files.
        image[:16] = b"CPM     " + bytes.fromhex("04 00 10 00 81 00 3c 20")
    elif marker == 0xB0:
        image[0x50:0x58] = b"DOUBLE-D"
    elif marker == 0xF0:
        image[0x50:0x58] = b"QUAD.CAP"
    path = tmp_path / "renamed.img"
    path.write_bytes(image)

    assert controller.open_disk(str(path))
    fs = controller.filesystem
    assert isinstance(fs, CPMFilesystem)
    assert controller.write_block_reason is None
    assert controller.detect_format()[0] == "cpm_5.25_northstar_" + variant
    assert fs.dpb.dsm == dsm
    target = "/U3:SAMPLE.BIN"
    assert controller.read_stored_file(target) == data
    size, directory, block, sectors = LAYOUTS[marker]
    assert controller.physical_format.total_bytes == size
    assert controller.get_file_allocation_units(target) == [block]
    layout = fs.get_disk_map_layout()
    assert all(layout["get_sector_type"](n) == "directory" for n in directory)
    assert all(layout["get_allocation_unit"](n) == block for n in sectors)
    spans = list(fs.iter_file_spans(target))
    assert [s.lba for s in spans if s.role == "data"] == sectors
    assert spans[-1].role == "slack" and spans[-1].length == 128
    assert path.read_bytes() == image


@pytest.mark.parametrize("truncated", [False, True])
def test_unlabelled_single_density_bios_dpb(controller, tmp_path, truncated):
    image, data = _image(0x10)
    image[:1024] = bytes(1024)
    image[8:24] = b"Digital Research"
    image[0x1DB0:0x1DBF] = bytes.fromhex("14 00 03 07 00 4f 00 3f 00 c0 00 10 00 03 00")
    path = tmp_path / "horizon.img"
    path.write_bytes(image[:-128] if truncated else image)
    assert controller.open_disk(str(path))
    if truncated:
        assert controller.filesystem is None
        assert controller.driver.read_only
        assert "truncated" in controller.disk.sector_info(349).flags
    else:
        assert controller.read_file("/U3:SAMPLE.BIN") == data
        assert controller.import_file("/", "HELLO.TXT", b"h" * 128)
        controller.close_disk()
        assert path.read_bytes()[: 30 * 256] == image[: 30 * 256]
        assert controller.open_disk(str(path))
        assert controller.read_file("/HELLO.TXT") == b"h" * 128


@pytest.mark.parametrize(
    "error",
    ["no_marker", "wrong_size", "wrong_block_size", "out_of_range", "shared", "zeros"],
)
def test_nsi_requires_matching_format_and_complete_allocations(
    controller, tmp_path, error
):
    image, _ = _image(0x90)
    end = 27 * 512
    if error == "no_marker":
        image[0x50:0x60] = b" " * 16
    elif error == "wrong_size":
        image[0x5C] = 0xF0  # only half a quad image
    elif error == "wrong_block_size":
        image[0x5C] = 0xB0
        image[end - 15] = 3  # surplus pointer for a seven-record extent
    elif error == "out_of_range":
        image[end - 16] = 165
    elif error == "shared":
        image[end - 64 : end - 32] = image[end - 32 : end]
        image[end - 64] = 1
    else:
        for lba in LAYOUTS[0x90][1]:
            image[lba * 512 : (lba + 1) * 512] = bytes(512)
    path = tmp_path / "damaged.nsi"
    path.write_bytes(image)
    assert controller.open_disk(str(path))
    assert controller.filesystem is None
    assert controller.physical_format.total_bytes == len(image)
    assert controller.driver.read_only


def test_cpm_nsi_preserves_image_container(controller, tmp_path):
    image, _ = _image(0xF0)
    path = tmp_path / "capture.nsi"
    path.write_bytes(image)
    assert controller.open_disk(str(path))
    assert controller.write_block_reason is None
    with pytest.raises(PermissionError):
        controller.driver.write_sector(2, 0, 0, bytes(512))
    with pytest.raises(OSError):
        controller.export_disk(str(tmp_path / "new.imd"), "IMD")
    copy = tmp_path / "copy.nsi"
    assert controller.export_disk(str(copy), "IMG")
    assert controller.write_block_reason is None
    assert path.read_bytes() == copy.read_bytes() == image


@pytest.mark.parametrize(
    "marker,capacity",
    [(0x10, 78 * 1024), (0x90, 163 * 1024), (0xB0, 81 * 2048), (0xF0, 169 * 2048)],
)
def test_full_disk_sector_order_and_last_delete(controller, tmp_path, marker, capacity):
    image, _ = _image(marker)
    single = marker == 0x10
    bps = 256 if single else 512
    start = 30 if single else 20
    order = range(10) if single else [0, 5, 1, 6, 2, 7, 3, 8, 4, 9]
    if marker == 0xB0:
        # The last half-block of a 35-track D48 disk cannot be allocated.
        for lba in [344, 349]:
            image[lba * bps : (lba + 1) * bps] = b"!" * bps
    path = tmp_path / "disk.NSI"
    path.write_bytes(image)
    assert controller.open_disk(str(path))
    assert controller.delete_item("/U3:SAMPLE.BIN")
    controller.close_disk()
    deleted = bytearray(image)
    deleted[(LAYOUTS[marker][1][-1] + 1) * bps - 32] = 0xE5
    assert path.read_bytes() == deleted
    assert controller.open_disk(str(path))
    assert controller.filesystem.list_directory("/") == []
    assert controller.write_file("/EMPTY.BIN", b"")
    controller.close_disk()
    assert controller.open_disk(str(path))
    assert controller.read_stored_file("/EMPTY.BIN") == b""
    assert controller.delete_item("/EMPTY.BIN")

    # Distinct records expose skew or head-order mistakes even if the reader
    # and writer agree. A full quad disk crosses the track 34/35 boundary.
    payload = b"".join(i.to_bytes(2, "little") * 64 for i in range(capacity // 128))
    assert controller.import_file("/", "ALL.BIN", payload)
    raw = path.read_bytes()
    assert len(raw) == len(image)
    assert raw[: start * bps] == image[: start * bps]
    logical = b"".join(
        raw[(track + s) * bps : (track + s + 1) * bps]
        for track in range(start, len(raw) // bps, 10)
        for s in order
    )
    assert logical[2048:] == payload + (b"!" * 1024 if marker == 0xB0 else b"")
    assert logical[:12] == b"\x00ALL     BIN"
    assert logical[12] == (0 if marker in (0x10, 0x90) else 1)
    assert logical[15] == 128
    with pytest.raises(OSError, match="free space"):
        controller.save_file_to_image("/ALL.BIN", payload + b"x")
    controller.close_disk()
    assert path.read_bytes() == raw
    assert controller.open_disk(str(path))
    assert controller.read_stored_file("/ALL.BIN") == payload


@pytest.mark.parametrize("protected", [True, False])
def test_replace_preserves_user_and_attributes(controller, tmp_path, protected):
    image, data = _image(0x90)
    entry = 27 * 512 - 32
    for flag in (1, 10, 11):
        image[entry + flag] |= 0x80
    if protected:
        image[entry + 9] |= 0x80
    path = tmp_path / "attr.dsk"
    path.write_bytes(image)
    assert controller.open_disk(str(path))
    target = "/U3:SAMPLE.BIN"
    assert controller.read_stored_file(target) == data
    if protected:
        with pytest.raises(PermissionError, match="read-only"):
            controller.save_file_to_image(target, b"replacement")
        with pytest.raises(PermissionError, match="read-only"):
            controller.delete_item(target)
        assert path.read_bytes() == image
        return

    assert controller.write_file("/SAMPLE.BIN", b"a" * 128)
    content = b"b" * 16_385
    assert controller.save_file_to_image(target, content)
    controller.close_disk()
    raw = path.read_bytes()
    for slot in [1, 2]:
        offset = 20 * 512 + 32 * slot
        assert raw[offset : offset + 12] == image[entry : entry + 12]
    assert controller.open_disk(str(path))
    assert controller.read_stored_file(target) == content + b"\x1a" * 127
    assert controller.read_stored_file("/SAMPLE.BIN") == b"a" * 128


@pytest.mark.parametrize(
    "field,literal,ordinary",
    [(b"ABC.Z80 BAK", "ABC.Z80.BAK", "ABC.Z80"), (b"NOTES.     ", "NOTES.", "NOTES")],
)
def test_legacy_dot_in_stem_cannot_target_a_neighbor(
    controller, tmp_path, field, literal, ordinary
):
    image, data = _image(0x90)
    slot = 27 * 512 - 32
    image[slot + 1 : slot + 12] = field
    path = tmp_path / "names.nsi"
    path.write_bytes(image)
    assert controller.open_disk(str(path))
    if literal.endswith("."):
        with pytest.raises(FileExistsError):
            controller.import_file("/", "U3:" + literal, b"collision")
    assert controller.import_file("/", "U3:" + ordinary, b"x" * 128)
    target = "/U3:" + literal
    neighbor = "/U3:" + ordinary
    assert controller.read_stored_file(target) == data
    assert controller.get_file_allocation_units(target) == [2]
    if literal.endswith("."):
        assert controller.save_file_to_image(target, b"y" * 128)
        assert controller.read_stored_file(target) == b"y" * 128
    else:
        with pytest.raises(ValueError, match="8.3"):
            controller.save_file_to_image(target, b"y" * 128)
    assert controller.read_stored_file(neighbor) == b"x" * 128
    assert controller.delete_item(target)
    controller.close_disk()
    assert controller.open_disk(str(path))
    assert [f.path for f in controller.filesystem.list_directory("/")] == [neighbor]
    assert controller.read_stored_file(neighbor) == b"x" * 128
    if literal.endswith("."):
        # With the literal gone, the dotted alias for NOTES is available.
        assert controller.delete_item(target)
        assert controller.list_directory_strict() == []
    else:
        with pytest.raises(FileNotFoundError):
            controller.delete_item(target)


def test_conflicting_manual_profile_cannot_write(controller, tmp_path):
    image, _ = _image(0x90)
    path = tmp_path / "disk.nsi"
    path.write_bytes(image)
    assert controller.open_disk(str(path))
    # Seven records and block 2 are plausible in either allocation size.
    # The 2 KiB interpretation would overwrite different physical sectors.
    dpb = replace(controller.filesystem.dpb, bsh=4, blm=15, dsm=81, al0=128, exm=1)
    wrong = CPMFilesystem(controller.disk, config=dpb)
    assert wrong.has_consistent_file_allocations()
    assert wrong.read_only
    with pytest.raises(PermissionError, match="marker"):
        wrong.delete("/U3:SAMPLE.BIN")
    with pytest.raises(PermissionError, match="marker"):
        wrong.write_file("/NEW.BIN", b"x")
    assert path.read_bytes() == image


def test_mixed_directory_fill_stays_read_only(controller, tmp_path):
    image, data = _image(0x90)
    image[20 * 512 : 20 * 512 + 32] = bytes(32)
    path = tmp_path / "mixed.nsi"
    path.write_bytes(image)
    assert controller.open_disk(str(path))
    assert controller.read_stored_file("/U3:SAMPLE.BIN") == data
    with pytest.raises(PermissionError, match="zero-filled"):
        controller.delete_item("/U3:SAMPLE.BIN")
    assert path.read_bytes() == image


def _erased_disk(variant):
    image, data = _image(0x90)
    image[: 20 * 512] = b"\xe5" * (20 * 512)
    # Only the four sectors in Lifeboat order are directory material.
    for n in [23, 24, 28, 29]:
        image[n * 512 : (n + 1) * 512] = b"x" * 512
    end = 27 * 512
    image[end - 31 : end - 20] = b"/       DOC"
    if variant == "ambiguous":
        # A single 128-byte record in block 2 fits either allocation size.
        image[end - 17] = 1
    else:
        # Nine records require a second 1 KiB pointer.
        image[end - 17] = 9
        image[end - 15] = 3
        data += b"!" * 128 + b"x" * 128
    if variant == "no_data":
        image[end - 32 : end] = b"\xe5" * 32
    if variant == "other_skew":
        image[23 * 512 : 24 * 512] = image[26 * 512 : 27 * 512]
        image[26 * 512 : 27 * 512] = b"x" * 512
    return image, data


@pytest.mark.parametrize("extension", [".img", ".dsk", ".nsi"])
def test_erased_tracks_keep_file_bytes_on_fresh_reopen(controller, tmp_path, extension):
    image, data = _erased_disk("unique")
    source = tmp_path / "source.NSI"
    source.write_bytes(image)
    assert controller.open_disk(str(source))
    copy = tmp_path / ("copy" + extension)
    assert controller.export_disk(str(copy), "IMG")
    controller.close_disk()
    assert source.read_bytes() == copy.read_bytes() == image
    assert controller.open_disk(str(copy))
    assert controller.detect_format()[0] == "cpm_5.25_northstar_ssdd_1k"
    [doc] = controller.filesystem.list_directory("/")
    assert doc.name == "/.DOC" and doc.path == "/U3:/.DOC"
    assert controller.read_stored_file(doc.path) == data
    assert controller.filesystem.suggest_host_name(doc.name) == "_.DOC"
    assert controller.driver.read_only and controller.write_block_reason
    assert "marker" in controller.filesystem.write_block_reason
    with pytest.raises(PermissionError, match="marker"):
        controller.delete_item(doc.path)
    with pytest.raises(PermissionError, match="marker"):
        controller.filesystem.write_file("/NEW.TXT", b"new")
    assert copy.read_bytes() == image


@pytest.mark.parametrize("variant", ["ambiguous", "other_skew", "no_data"])
def test_erased_system_tracks_need_unique_default_layout(controller, tmp_path, variant):
    image, _ = _erased_disk(variant)
    path = tmp_path / "data.NSI"
    path.write_bytes(image)
    assert controller.open_disk(str(path))
    assert controller.filesystem is None and controller.driver.read_only
    copy = tmp_path / "sector-only.nsi"
    assert controller.export_disk(str(copy), "IMG")
    target = tmp_path / "backup.dsk"
    target.write_bytes(b"keep")
    with pytest.raises(ValueError, match="nsi"):
        controller.export_disk(str(target), "IMG")
    assert target.read_bytes() == b"keep"
    controller.close_disk()
    assert copy.read_bytes() == image
    assert controller.open_disk(str(copy))
    assert controller.filesystem is None and controller.driver.read_only


def test_unidentified_nsi_dialog_requires_suffix(controller, tmp_path):
    from PyQt6.QtWidgets import QApplication, QWidget

    from fatfloppy.gui.dialogs import SaveAsDialog

    app = QApplication.instance() or QApplication([])
    path = tmp_path / "unknown.NSI"
    path.write_bytes(bytes(89_600))
    assert controller.open_disk(str(path))
    parent = QWidget()
    parent.controller = controller
    dialog = SaveAsDialog(str(path), "IMG", parent, controller.physical_format)
    try:
        assert dialog.driver_combo.count() == 1
        assert dialog.driver_combo.currentText().endswith("(.nsi)")
        assert dialog.get_selection() == (str(tmp_path / "unknown-copy.NSI"), "IMG")
        for file_name in ("copy.img", "copy.bin", "disk"):
            dialog.file_name_input.setText(file_name)
            with pytest.raises(ValueError, match="nsi"):
                dialog.get_selection()
    finally:
        dialog.close()
        parent.close()
        app.processEvents()
