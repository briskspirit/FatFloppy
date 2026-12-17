"""Recovered bytes must be identified and never overwrite an existing host file."""

import struct
from pathlib import Path

import pytest

from fatfloppy.core.apollo_aegis import parse_lv_label
from fatfloppy.core.cbm_layout import layout_for_variant
from fatfloppy.core.controller import DiskController
from fatfloppy.gui.extraction import Extraction, Output

from .test_42_cbm_filesystem_read import d64_with_file
from .test_53_aegis_parser import AegisVolumeBuilder


@pytest.fixture
def controller():
    disk = DiskController()
    yield disk
    disk.close_disk()


def test_short_fat_chain_cannot_replace_a_good_host_copy(controller, tmp_path):
    image = tmp_path / "broken.img"
    assert controller.format_disk_media("ibm_5.25_160k", file_path=str(image))
    assert controller.write_file("/TEST.TXT", b"X" * 1024)
    controller.close_disk()

    # Set clusters 2 and 3 to end of chain in both FATs. The directory
    # still advertises two clusters for the file, but only one is reachable.
    raw = bytearray(image.read_bytes())
    for start in (512, 1024):
        raw[start + 3 : start + 6] = bytes.fromhex("ff ff ff")
    image.write_bytes(raw)
    assert controller.open_disk(str(image))
    assert controller.list_directory()[0]["size"] == 1024

    existing = tmp_path / "TEST.TXT"
    existing.write_bytes(b"original")
    transfer = Extraction(controller)
    result = transfer.run([Output("/TEST.TXT", existing, False, replace=True)])
    assert "0 copied, 0 partial, 0 skipped, 1 failed." in result.summary()
    assert "cannot replace" in result.errors[0]
    assert existing.read_bytes() == b"original"

    recovered = tmp_path / "recovered"
    result = transfer.run([Output("/", recovered, True)])
    assert result.partial == ["/TEST.TXT"]
    assert "0 copied, 1 partial, 0 skipped, 0 failed." in result.summary()
    assert (recovered / "TEST.TXT").read_bytes() == b"X" * 512
    assert image.read_bytes() == raw


def test_apollo_wbak_distinguishes_damage_from_storage_headers(controller, tmp_path):
    image = Path(__file__).parents[1] / "resources" / "APOLLO" / "disk8.img"
    assert controller.open_disk(str(image))
    files = ["cpt", "cleanup_v1.0", "srf"]
    result = Extraction(controller).run(
        [Output("/install/com/" + name, tmp_path / name, False) for name in files]
    )
    # cleanup has a 32-byte storage header. srf has a damaged duplicate,
    # but first-match lookup resolves the clean copy.
    assert result.partial == ["/install/com/cpt"]
    assert "2 copied, 1 partial, 0 skipped, 0 failed." in result.summary()
    assert len((tmp_path / "cpt").read_bytes()) == 33212
    assert len((tmp_path / "cleanup_v1.0").read_bytes()) == 1226 - 32


def test_aegis_damaged_page_counts_as_partial_even_at_full_length(controller, tmp_path):
    raw = bytearray(AegisVolumeBuilder().with_file("file", size=100).build())
    # Point the first data page of slot 2 (after both roots) outside the disk.
    _, head = parse_lv_label(raw, lv_base=1).vtoc_map[0]
    struct.pack_into(">I", raw, (head + 1) * 1024 + 0x19C + 0x40, 0xFFFF)
    image = tmp_path / "damaged.img"
    image.write_bytes(raw)
    assert controller.open_disk(str(image))
    target = tmp_path / "recovered"
    result = Extraction(controller).run([Output("/file", target, False)])
    assert result.partial == ["/file"]
    assert result.copied == 0
    assert target.read_bytes() == bytes(100)


@pytest.mark.parametrize(
    "fault,size",
    [
        ("cycle", 254),
        ("bad_link", 254),
        ("bad_start", 0),
        ("bad_end", 254),
        ("unclosed", 300),
    ],
)
def test_cbm_broken_chain_salvage_requires_a_new_file(
    controller, tmp_path, fault, size
):
    raw = d64_with_file(b"C" * 300)
    layout = layout_for_variant("D64", 35)
    first = layout.sectors_before(17) * 256
    directory = (layout.sectors_before(18) + 1) * 256
    if fault == "cycle":
        raw[first : first + 2] = bytes([17, 0])
    elif fault == "bad_link":
        raw[first] = 99
    elif fault == "bad_start":
        raw[directory + 3] = 99
    elif fault == "bad_end":
        raw[first + 10 * 256 + 1] = 0
    else:
        raw[directory + 2] &= 0x7F
    image = tmp_path / "broken.d64"
    image.write_bytes(raw)
    assert controller.open_disk(str(image))
    source = controller.list_directory()[0]["path"]
    target = tmp_path / "HELLO"
    target.write_bytes(b"existing host copy")
    transfer = Extraction(controller)
    result = transfer.run([Output(source, target, False, replace=True)])
    assert "cannot replace" in result.errors[0]
    assert target.read_bytes() == b"existing host copy"
    recovered = tmp_path / "recovered"
    result = transfer.run([Output(source, recovered, False)])
    assert result.partial == [source]
    assert recovered.read_bytes() == b"C" * size
    assert image.read_bytes() == raw


def test_cbm_closed_empty_file_is_complete(controller, tmp_path):
    image = tmp_path / "empty.d64"
    image.write_bytes(d64_with_file(b""))
    assert controller.open_disk(str(image))
    target = tmp_path / "empty"
    result = Extraction(controller).run([Output("/HELLO", target, False)])
    assert result.summary() == "1 copied, 0 partial, 0 skipped, 0 failed."
    assert target.read_bytes() == b""


@pytest.mark.parametrize(
    "fault,size", [("cycle", 512), ("short", 512), ("bad_last_index", 1024)]
)
def test_hdos_incomplete_group_chain_reports_only_unique_sectors(
    controller, tmp_path, fault, size
):
    image = tmp_path / "broken.h8d"
    profile = "hdos_5.25_100k"
    payload = b"A" * 512 + b"B" * 256
    assert controller.format_disk_media(profile, file_path=str(image))
    assert controller.write_file("/KEEP.BIN", payload)
    controller.close_disk()

    raw = bytearray(image.read_bytes())
    directory_lba, grt_lba = struct.unpack_from("<HH", raw, 9 * 256 + 3)
    entry = directory_lba * 256
    first = raw[entry + 16]
    if fault == "bad_last_index":
        raw[entry + 18] = 255
    else:
        raw[grt_lba * 256 + first] = first if fault == "cycle" else 0
    image.write_bytes(raw)
    assert controller.open_disk(str(image), "IMG", format_info={"format_name": profile})
    assert controller.list_directory()[0]["size"] == size
    transfer = Extraction(controller)
    host = tmp_path / "KEEP.BIN"
    host.write_bytes(b"keep this")
    result = transfer.run([Output("/KEEP.BIN", host, False, replace=True)])
    assert "cannot replace" in result.errors[0]
    assert host.read_bytes() == b"keep this"

    recovered = tmp_path / "recovered"
    result = transfer.run([Output("/KEEP.BIN", recovered, False)])
    assert result.partial == ["/KEEP.BIN"]
    data = recovered.read_bytes()
    assert len(data) == size
    assert data[: len(payload)] == payload[:size]
    assert image.read_bytes() == raw
