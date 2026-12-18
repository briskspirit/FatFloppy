"""Physical H17 filesystem evidence and controller operations."""

import struct
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.drivers.h17 import H17ImageDriver
from fatfloppy.core.h17_mount import (
    can_write_h17,
    confirmed_cpm,
    confirmed_hdos,
)
from fatfloppy.core.h17_recording import (
    H17Recording,
    h17_geometry,
    h17_image_format,
    h17_image_recording,
)
from fatfloppy.core.image_verification import inventory

from .h17_board import H17Board

_RESOURCES = Path(__file__).parents[1] / "resources"
_HDOS = _RESOURCES / "HDOS" / "HDOS_2-0_TEST.h17disk"
_CPM = _RESOURCES / "cpm_h17" / "cpm22_h17_disk_1.h17disk"
_CPM_I = _RESOURCES / "cpm_h17" / "cpm22_h17_disk_i.h17disk"


def _payload(controller):
    return b"".join(
        controller.disk.inspect_sector(i).data
        for i in range(controller.physical_format.total_sectors)
    )


@pytest.mark.parametrize("source", [_CPM, _CPM_I])
def test_stock_h17_bios_confirms_cpm_skew_and_allocation(source, tmp_path):
    path = tmp_path / source.name
    path.write_bytes(source.read_bytes())
    c = DiskController()
    try:
        assert c.open_disk(str(path))
        data = _payload(c)
        assert confirmed_cpm(data, c.physical_format)
        assert not confirmed_hdos(data, c.physical_format)
        assert c.filesystem.dpb.skew == 4 and c.filesystem.dpb.cks == 16
        assert not c.filesystem.inferred_layouts and not c.write_block_reason
        prior = c.read_stored_file("/BIOS.SYS")
        assert prior
        # One stock distribution uses every available allocation block.
        assert c.delete_item("/ASM.COM")
        assert c.import_file("/", "NEW.TXT", b"x" * 128)
        assert c.open_disk(str(path))
        assert _payload(c)[:7680] == data[:7680]
        assert c.read_stored_file("/BIOS.SYS") == prior
        assert c.read_stored_file("/NEW.TXT") == b"x" * 128
    finally:
        c.close_disk()


def test_broken_translation_and_user_file_copy_cannot_confirm_bios(tmp_path):
    path = tmp_path / _CPM.name
    path.write_bytes(_CPM.read_bytes())
    c = DiskController()
    try:
        assert c.open_disk(str(path))
        # Offset 6908 begins the translation in this stock disk's boot area.
        # Other copies of the same DPB and translation remain in its files.
        sector = bytearray(c.driver.read_sector(2, 0, 6))
        sector[6908 % 256] ^= 1
        c.driver.write_sector(2, 0, 6, bytes(sector))
        c.flush()
        assert c.open_disk(str(path))
        assert not confirmed_cpm(_payload(c), c.physical_format)
        assert len(c.filesystem.inferred_layouts) > 1 and c.write_block_reason
    finally:
        c.close_disk()


def test_hdos_label_confirms_recording_even_for_volume_zero():
    c = DiskController()
    try:
        assert c.open_disk(str(_HDOS))
        data = bytearray(_payload(c))
        assert data[9 * 256] == 0
        assert confirmed_hdos(data, c.physical_format)
        assert not confirmed_cpm(data, c.physical_format)
        for offset in (7, 10, 12, 14, 16, 79):
            bad = data.copy()
            bad[9 * 256 + offset] ^= 1
            assert not confirmed_hdos(bad, c.physical_format)
    finally:
        c.close_disk()


def _recording(source):
    return H17Recording.from_driver(H17ImageDriver(str(source)))


def _double_sided(tmp_path, tracks):
    profile = "hdos_5.25_200k_dssd" if tracks == 40 else "hdos_5.25_400k_dssd"
    base = tmp_path / "base.img"
    c = DiskController()
    assert c.format_disk_media(profile, file_path=str(base))
    assert c.write_file("/KEEP.TXT", b"preserve")
    c.close_disk()
    data = bytearray(base.read_bytes())
    # Complete the HDOS 3.02 geometry fields omitted by the image formatter.
    struct.pack_into(
        "<BHHHB",
        data,
        9 * 256 + 9,
        0x30,
        10,
        tracks * 20,
        256,
        1 if tracks == 40 else 3,
    )
    data[9 * 256 + 79] = 10
    return H17Recording(
        f"h17.{tracks}.ds",
        bytes(data),
        bytes(10) + b"\x01" * (tracks * 20 - 10),
        bytes(range(10)) * (tracks * 2),
        bytes(i // 10 for i in range(tracks * 20)),
    )


@pytest.fixture
def mount(monkeypatch):
    """Replace only the hardware capture. All filesystem checks run on the driver."""
    c = DiskController()

    def open_capture(recording, *, writable=False):
        def initialize(driver):
            if driver.initialized:
                return
            assert driver.h17_format == recording.format
            driver.initialized = True
            driver.usb = SimpleNamespace(major=1, minor=6)
            driver.measured_rpm = 300
            driver.physical_format = h17_geometry(recording.format)
            driver.image_data = recording.data
            driver.h17_volumes = recording.volumes
            driver.h17_order = recording.order
            driver.h17_tracks = recording.tracks
            driver.write_block_reason = "Unverified H17 filesystem"

        monkeypatch.setattr(GreaseweazleDriver, "initialize", initialize)
        assert c.open_disk(
            "test",
            "physical",
            drive_size="5.25",
            h17_format=recording.format,
            allow_physical_writes=writable,
        ), c.last_open_error
        return c

    yield open_capture
    c.close_disk()


@pytest.mark.parametrize("source", [_HDOS, _CPM, _CPM_I])
def test_physical_h17_matches_stock_image_and_requires_write_opt_in(mount, source):
    recording = _recording(source)
    c = mount(recording)
    reference = DiskController()
    try:
        assert reference.open_disk(str(source))
        assert inventory(c.filesystem) == inventory(reference.filesystem)
        assert c.filesystem.disk.driver is c.driver
        assert c.driver.h17_raw_export
        with pytest.raises(PermissionError):
            c.delete_item(next(iter(inventory(c.filesystem))))
    finally:
        reference.close_disk()
    assert c.physical_format == h17_geometry(recording.format)
    with pytest.raises(ValueError, match="H17"):
        c.set_format(c.known_formats["hdos_5.25_100k"])
    with pytest.raises(ValueError, match="H17"):
        c.set_geometry(h17_geometry("h17.80.ss"))
    assert c.disk.physical_format == c.driver.physical_format
    c = mount(recording, writable=True)
    assert not c.write_block_reason


@pytest.mark.parametrize("tracks", [40, 80])
def test_double_sided_hdos_retains_exact_head_mapping(mount, tracks, tmp_path):
    recording = _double_sided(tmp_path, tracks)
    c = mount(recording, writable=True)
    assert not c.write_block_reason
    assert c.read_file("/KEEP.TXT").startswith(b"preserve")
    assert _payload(c) == recording.data
    assert recording.tracks[10] == recording.volumes[10] == 1
    c.driver.h17_volumes = bytes(len(recording.volumes))
    assert not can_write_h17(c.driver, c.filesystem)
    image = tmp_path / "two.h17disk"
    recording.save(image)
    assert c.open_disk(str(image))
    assert c.filesystem.filesystem_type == "HDOS"
    assert c.read_file("/KEEP.TXT").startswith(b"preserve")


def test_hdos_header_volume_must_agree_with_recorded_track_zero(mount, tmp_path):
    logical = _double_sided(tmp_path, 40)
    legacy = replace(
        logical,
        tracks=bytes(i // 20 for i in range(800)),
        volumes=bytes(20) + b"\x01" * 780,
    )
    assert not mount(legacy, writable=True).write_block_reason
    for wrong in (
        replace(logical, volumes=legacy.volumes),
        replace(legacy, volumes=logical.volumes),
    ):
        c = mount(wrong, writable=True)
        assert c.write_block_reason and c.read_file("/KEEP.TXT").startswith(b"preserve")


@pytest.mark.parametrize("defect", ["volumes", "label", "free_chain", "bios"])
def test_h17_doubtful_layout_is_not_writable(mount, defect):
    recording = _recording(_CPM if defect == "bios" else _HDOS)
    data = bytearray(recording.data)
    if defect == "volumes":
        recording = replace(recording, volumes=recording.volumes[:-1] + b"\x01")
    elif defect == "label":
        data[9 * 256 + 16] ^= 1
    elif defect == "free_chain":
        grt = struct.unpack_from("<H", data, 9 * 256 + 5)[0]
        data[grt * 256] = 255
    else:
        data[6908] ^= 1
    c = mount(replace(recording, data=bytes(data)), writable=True)
    assert c.filesystem and c.write_block_reason
    with pytest.raises(PermissionError):
        c.import_file("/", "NO.TXT", b"blocked")
    assert not c.pending_physical_writes


def test_h17_manual_filesystem_cannot_bypass_drive_detection():
    c = DiskController()
    for options in (
        {"northstar_format": "northstar.fm.ss"},
        {"format_info": {"format_name": "hdos_5.25_100k"}},
    ):
        assert not c.open_disk(
            "test", "physical", drive_size="5.25", h17_format="h17.40.ss", **options
        )
        assert not c.driver


@pytest.mark.parametrize("source", [_CPM, _HDOS])
@pytest.mark.parametrize("suffix", [".h17disk", ".h17", ".h8d", ".img", ".dsk"])
def test_export_heathkit_captures_preserves_payload_and_files(
    mount, source, suffix, tmp_path
):
    recording = _recording(source)
    # The payload is in sector ID order even if the physical slots are not.
    recording = replace(recording, order=bytes(reversed(range(10))) * 40)
    c = mount(recording)
    expected = inventory(c.filesystem)
    physical = c.driver
    path = tmp_path / ("copy" + suffix)
    kind = "H17" if suffix.startswith(".h17") else "IMG"
    assert c.export_disk(str(path), kind)
    assert not physical.initialized and c.driver.driver_type == kind
    assert c.driver.file_path == str(path)
    assert inventory(c.filesystem) == expected
    if kind == "H17":
        assert _recording(path) == recording
    else:
        assert path.read_bytes() == recording.data
    assert c.open_disk(str(path))
    assert inventory(c.filesystem) == expected


def test_full_h17_export_of_unidentified_disk_keeps_all_headers(mount, tmp_path):
    recording = replace(
        _recording(_HDOS),
        data=b"?" * 102400,
        volumes=bytes(i % 251 for i in range(400)),
        order=bytes([1, 3, 5, 7, 9, 2, 4, 6, 8, 0]) * 40,
    )
    c = mount(recording, writable=True)
    assert not c.filesystem and not c.driver.h17_raw_export
    for suffix, kind in ((".h8d", "IMG"), (".imd", "IMD"), (".img", "H17")):
        path = tmp_path / ("bad" + suffix)
        with pytest.raises(ValueError, match="H17"):
            c.export_disk(str(path), kind)
        assert not path.exists()
    path = tmp_path / "full.h17disk"
    assert c.export_disk(str(path), "H17")
    assert _recording(path) == recording


def test_h17_export_rejects_changed_headers_before_publication(
    mount, tmp_path, monkeypatch
):
    recording = _recording(_HDOS)
    c = mount(recording)
    target = tmp_path / "result.h17disk"
    target.write_bytes(b"prior")
    assert not c.export_disk(str(target), "H17", is_cancelled=lambda: True)
    original_save = H17Recording.save

    def damaged_save(self, path):
        # A syntactically valid file containing incorrect volume bytes.
        original_save(replace(self, volumes=b"\x01" * 400), path)

    monkeypatch.setattr(H17Recording, "save", damaged_save)
    with pytest.raises(OSError, match="headers"):
        c.export_disk(str(target), "H17")
    assert target.read_bytes() == b"prior"
    assert H17Recording.from_driver(c.driver) == recording and c.driver.initialized
    assert list(tmp_path.iterdir()) == [target]


@pytest.fixture
def applied(monkeypatch):
    records = []

    def apply(driver, replacement):
        assert not driver.read_only and not driver.write_block_reason
        records.append(replacement)
        driver.image_data = replacement

    monkeypatch.setattr(GreaseweazleDriver, "apply_h17_image", apply)
    return records


@pytest.mark.parametrize(
    "source,remove,reserved", [("CPM", "/U0:ASM.COM", 30), ("HDOS", "/KEEP.TXT", 10)]
)
def test_h17_stage_each_edit_preserving_headers_and_other_files(
    mount, applied, tmp_path, source, remove, reserved
):
    recording = _recording(_CPM) if source == "CPM" else _double_sided(tmp_path, 40)
    recording = replace(
        recording, order=bytes(reversed(range(10))) * (len(recording.order) // 10)
    )
    c = mount(recording, writable=True)
    expected = inventory(c.filesystem)
    del expected[remove]
    assert c.delete_item(remove)
    assert c.import_file("/", "NEW.TXT", b"initial")
    assert c.read_file("/NEW.TXT").startswith(b"initial")
    assert c.write_file("/NEW.TXT", b"replacement")
    assert c.read_file("/NEW.TXT").startswith(b"replacement")
    assert len(applied) == 3
    assert all(
        item[: reserved * 256] == recording.data[: reserved * 256] for item in applied
    )
    assert not c.pending_physical_writes and not c.write_block_reason
    target = tmp_path / "edited.h17disk"
    assert c.export_disk(str(target), "H17")
    assert _recording(target) == replace(recording, data=applied[-1])
    actual = inventory(c.filesystem)
    del actual["/U0:NEW.TXT" if source == "CPM" else "/NEW.TXT"]
    assert actual == expected


def test_h17_preflight_detects_corrupt_edited_catalog_before_drive_writes(
    mount, applied, monkeypatch, tmp_path
):
    protected = mount(_recording(_HDOS), writable=True)
    with pytest.raises(PermissionError, match="write-protected"):
        protected.delete_item("/ASM.ABS")
    original = _double_sided(tmp_path, 40)
    c = mount(original, writable=True)
    check = c._check_h17_copy

    def changed_copy(path, recording):
        copy = check(path, recording)
        if recording.data != original.data:
            # Force the final allocation check to see a conflicting chain.
            def corrupt():
                raise OSError("Corrupt GRT")

            monkeypatch.setattr(copy.filesystem, "_prepare_mutation", corrupt)
        return copy

    monkeypatch.setattr(c, "_check_h17_copy", changed_copy)
    with pytest.raises(OSError, match="allocation map"):
        c.delete_item("/KEEP.TXT")
    assert not applied
    assert H17Recording.from_driver(c.driver) == original
    assert c.read_file("/KEEP.TXT") and not c.write_block_reason


def test_h17_failed_physical_apply_invalidates_files_and_exports(
    mount, monkeypatch, tmp_path
):
    recording = _recording(_CPM_I)
    c = mount(recording, writable=True)

    def failed_write(_data):
        raise OSError("Changed media")

    monkeypatch.setattr(c.driver, "apply_h17_image", failed_write)
    with pytest.raises(OSError, match="Changed media"):
        c.import_file("/", "NEW.TXT", b"test")
    assert not c.filesystem and c.write_block_reason and not c.pending_physical_writes
    assert c.disk.inspect_sector(0).data is None
    target = tmp_path / "stale.h17disk"
    with pytest.raises(OSError, match="Reopen"):
        c.export_disk(str(target), "H17")
    assert not target.exists()


def test_stock_cpm_edit_survives_usb_flux_and_preserves_shuffled_slots(monkeypatch):
    order = bytes([1, 3, 5, 7, 9, 0, 2, 4, 6, 8]) * 40
    recording = replace(_recording(_CPM_I), order=order)
    board = H17Board(
        monkeypatch,
        h17_geometry(recording.format),
        recording.data,
        order=order,
        volumes=recording.volumes,
        tracks=recording.tracks,
        first_sector=8,
        drive="1",
    )
    c = DiskController()
    try:
        assert c.open_disk(
            "simulated",
            "physical",
            drive_size="5.25",
            drive_letter="1",
            h17_format=recording.format,
            allow_physical_writes=True,
        ), c.last_open_error
        assert H17Recording.from_driver(c.driver) == recording
        prior = inventory(c.filesystem)
        assert c.import_file("/", "NEW.TXT", b"p" * 384)
        assert c.read_stored_file("/NEW.TXT") == b"p" * 384
        current = inventory(c.filesystem)
        del current["/U0:NEW.TXT"]
        assert current == prior
        changed = {
            (track, 0)
            for track in range(40)
            if recording.data[track * 2560 : (track + 1) * 2560]
            != c.driver.image_data[track * 2560 : (track + 1) * 2560]
        }
        assert changed and board.writes == dict.fromkeys(changed, 1)
        assert all(track >= 3 for track, _ in changed)
        assert (
            b"".join(board.recorded_track(i, 0) for i in range(40))
            == c.driver.image_data
        )
        for track, head in changed:
            headers = board.recorded_headers(track, head)
            assert bytes(h[2] for h in headers) == order[track * 10 : (track + 1) * 10]
    finally:
        c.close_disk()


@pytest.mark.parametrize(
    "profile,recording,suffix,flags",
    [
        ("hdos_5.25_100k", "h17.40.ss", ".h17disk", 0),
        ("hdos_5.25_100k", "h17.40.ss", ".h8d", 0),
        ("hdos_5.25_100k", "h17.40.ss", ".img", 0),
        ("hdos_5.25_100k", "h17.40.ss", ".dsk", 0),
        ("hdos_5.25_200k_dssd", "h17.40.ds", ".h17disk", 1),
        ("hdos_5.25_400k_dssd", "h17.80.ds", ".h8d", 3),
    ],
)
def test_new_hdos_data_image_is_a_confirmed_h17_source(
    mount, tmp_path, profile, recording, suffix, flags
):
    image = tmp_path / ("new" + suffix)
    c = DiskController()
    try:
        assert c.format_disk_media(
            profile,
            file_path=str(image),
            disk_type="H17" if suffix == ".h17disk" else "IMG",
        )
        assert c.import_file("/", "DEMO.TXT", b"loaded")
        assert c.open_disk(str(image))
        assert h17_image_format(c) == recording
        capture = h17_image_recording(c)
        label = capture.data[9 * 256 : 10 * 256]
        assert label[8:10] == bytes([0, 0x20])  # HDOS 2 data disk
        assert struct.unpack_from("<HHHB", label, 10) == (
            10,
            len(capture.data) // 256,
            256,
            flags,
        )
        assert label[79] == 10
        assert capture.volumes == bytes(10) + bytes([label[0]]) * (
            len(capture.volumes) - 10
        )
    finally:
        c.close_disk()
    physical = mount(capture, writable=True)
    assert physical.read_file("/DEMO.TXT").startswith(b"loaded")
    assert not physical.write_block_reason
