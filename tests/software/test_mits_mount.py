"""Hard-sector controller and filesystem safety on full MITS frame captures."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.image_verification import inventory
from fatfloppy.core.mits_recording import (
    MITSRecording,
    mits_image_recording,
    mits_profile,
)

from .test_altair_fs import AltairDisk

RESOURCES = Path(__file__).parents[1] / "resources/mits"
MINI = "cpm22at11_mini_5inch.dsk"
LIFE = "lifeboat_cpm22_8inch.dsk"


@pytest.fixture
def mount(monkeypatch):
    """Use exactly the driver's normal capture installer without a USB connection."""
    controller = DiskController()

    def open_capture(recording, *, writable=False):
        def initialize(driver):
            if driver.initialized:
                return
            driver.initialized = True
            driver.usb = SimpleNamespace(major=1, minor=6)
            driver.install_mits_capture(recording)
            driver.measured_rpm = driver.physical_format.rpm
            driver.write_block_reason = "Unverified MITS filesystem"

        monkeypatch.setattr(GreaseweazleDriver, "initialize", initialize)
        assert controller.open_disk(
            "test",
            "physical",
            drive_size="5.25" if recording.format == "mits.mini" else "8",
            mits_format=recording.format,
            allow_physical_writes=writable,
        ), controller.last_open_error
        return controller

    yield open_capture
    controller.close_disk()


@pytest.mark.parametrize("name", [LIFE, MINI, "synthetic_altair_mini.dsk"])
def test_physical_mits_matches_disk_image_and_preserves_every_frame(
    mount, name, tmp_path
):
    reference = DiskController()
    try:
        assert reference.open_disk(str(RESOURCES / name))
        recording = mits_image_recording(reference)
        c = mount(recording)
        assert c.write_block_reason
        assert c.filesystem and c.filesystem.disk.driver is c.driver
        assert inventory(c.filesystem) == inventory(reference.filesystem)
        for lba in range(reference.physical_format.total_sectors):
            assert (
                reference.disk.inspect_sector(lba).data
                == c.disk.inspect_sector(lba).data
            )
        with pytest.raises(PermissionError):
            c.write_file("/TEST", b"forbidden")
        with pytest.raises(ValueError, match="override"):
            c.set_format(mits_profile(recording.format, c.driver.native_framing))
        with pytest.raises(ValueError, match="override"):
            c.set_geometry(replace(c.physical_format, rpm=123))
        target = tmp_path / "capture.dsk"
        with pytest.raises(ValueError, match="dsk"):
            c.export_disk(str(target), "IMG")
        assert c.export_disk(str(target), "MITS_DSK")
        assert c.driver.driver_type == "MITS_DSK"
        assert target.read_bytes() == recording.data
        assert inventory(c.filesystem) == inventory(reference.filesystem)
    finally:
        reference.close_disk()


@pytest.mark.parametrize("mini", [True, False])
def test_bad_native_slot_is_inspectable_and_copied_literally(mount, mini, tmp_path):
    disk = AltairDisk(mini)
    lba = 7 * disk.spt + 1
    disk.raw[137 * lba + 4] ^= 1
    original = MITSRecording("mits.mini" if mini else "mits.8", bytes(disk.raw))
    c = mount(original, writable=True)
    assert c.write_block_reason
    assert c.disk.inspect_sector(lba).info.flags
    target = tmp_path / "save.dsk"
    target.write_bytes(b"old")
    assert not c.export_disk(str(target), "MITS_DSK", is_cancelled=lambda: True)
    assert target.read_bytes() == b"old"
    assert c.export_disk(str(target), "MITS_DSK")
    assert target.read_bytes() == original.data
    assert c.disk.inspect_sector(lba).info.flags


def test_options_reject_mixed_recordings_and_profiles():
    c = DiskController()
    for extra in (
        {"h17_format": "h17.40.ss"},
        {"northstar_format": "northstar.fm.ss"},
        {"format_info": {"name": "bogus"}},
    ):
        assert not c.open_disk(
            "test", "physical", drive_size="5.25", mits_format="mits.mini", **extra
        )
        assert "hard-sector recording" in c.last_open_error


@pytest.fixture
def writes(monkeypatch):
    """Emulate just the verified physical update; exercise the real image transaction."""
    from fatfloppy.core.mits_mount import can_write_mits

    applied = []

    def enable(driver, filesystem):
        if can_write_mits(driver, filesystem):
            driver.write_block_reason = None

    def apply(driver, data):
        assert not driver.read_only and not driver.write_block_reason
        applied.append(data)
        driver.install_mits_capture(MITSRecording(driver.mits_format, data))

    monkeypatch.setattr(GreaseweazleDriver, "enable_filesystem_writes", enable)
    monkeypatch.setattr(GreaseweazleDriver, "apply_mits_image", apply, raising=False)
    return applied


@pytest.mark.parametrize("mini", [True, False])
def test_catalog_changes_commit_once_per_action_and_preserve_frames(
    mount, writes, mini
):
    disk = AltairDisk(mini)
    original = MITSRecording("mits.mini" if mini else "mits.8", bytes(disk.raw))
    c = mount(original, writable=True)
    assert c.filesystem and not c.write_block_reason
    assert c._mutate(lambda _fs: False) is False
    assert not writes
    content = b"sample" * 57
    assert c.import_file("/", "TEST", content)
    assert c.read_stored_file("/TEST") == content
    assert c.write_file("/TEST", content[::-1])
    assert c.read_stored_file("/TEST") == content[::-1]
    assert c.delete_item("/TEST")
    assert not c.list_directory_strict()
    assert len(writes) == 3
    assert c.driver.image_data == writes[-1]
    for data in writes:
        assert len(data) == len(original.data)
        if not mini:
            assert data[: 6 * 32 * 137] == original.data[: 6 * 32 * 137]
        for pos in (0, 1, 135, 136):
            assert data[pos::137] == original.data[pos::137]


def test_application_failure_invalidates_physical_capture(mount, writes, monkeypatch):
    c = mount(MITSRecording("mits.mini", bytes(AltairDisk(True).raw)), writable=True)

    def fail(_data):
        raise OSError("media changed")

    monkeypatch.setattr(c.driver, "apply_mits_image", fail)
    with pytest.raises(OSError, match="media changed"):
        c.import_file("/", "TEST", b"data")
    assert c.filesystem is None and c.driver.read_only and not c.driver.image_data
    assert not writes
    with pytest.raises(OSError):
        c.driver.read_sector(0, 0, 0)


def test_boot_track_tampering_during_staging_aborts_before_writing(mount, writes):
    data = bytes(AltairDisk().raw)
    c = mount(MITSRecording("mits.8", data), writable=True)

    def damage(filesystem):
        # A valid boot-frame checksum cannot authorize changing even a
        # single byte of an otherwise unused boot trailer.
        driver = filesystem.disk.driver
        driver.image_data[136] ^= 1
        driver.dirty = True

    with pytest.raises(OSError, match="system tracks"):
        c._mutate(damage)
    assert not writes and c.driver.image_data == data and not c.write_block_reason


@pytest.mark.parametrize("name,fmt", [(LIFE, "mits.8"), (MINI, "mits.mini")])
def test_mits_cpm_edit_with_confirmed_bios(mount, writes, name, fmt):
    raw = (RESOURCES / name).read_bytes()
    source = MITSRecording(fmt, raw[: len(raw) // 137 * 137])
    c = mount(source, writable=True)
    assert not c.write_block_reason
    files = inventory(c.filesystem)
    content = bytes(range(256)) * 4
    assert c.import_file("/", "TEST.BIN", content)
    assert c.read_stored_file("/TEST.BIN") == content
    assert c.write_file("/TEST.BIN", content[::-1])
    assert c.read_stored_file("/TEST.BIN") == content[::-1]
    assert c.delete_item("/TEST.BIN")
    assert len(writes) == 3
    assert all(data[: 64 * 137] == raw[: 64 * 137] for data in writes)
    assert inventory(c.filesystem) == files


@pytest.mark.parametrize(
    "name,fmt,xlat", [(LIFE, "mits.8", 6441), (MINI, "mits.mini", 7611)]
)
def test_bad_bios_mapping_or_damaged_free_frame_locks_cpm_edits(mount, name, fmt, xlat):
    raw = (RESOURCES / name).read_bytes()
    original = raw[: len(raw) // 137 * 137]
    for issue in ("xlat", "address", "checksum"):
        data = bytearray(original)
        if issue == "xlat":
            slot, offset = divmod(xlat, 128)
            start = slot * 137
            data[start + 3 + offset] ^= 1
            data[start + 132] = (
                sum(data[start + 3 : start + 131]) + 1 - data[start + 2]
            ) % 256
        elif issue == "address":
            data[-137 + 1] ^= 1
        else:
            data[-137 + 4] ^= 1
        recording = MITSRecording(fmt, bytes(data))
        if issue == "xlat":
            # It is a valid DSK for exact copying. Its allocation layout
            # is insufficiently proven for in-place changes on the drive.
            recording.validate_for_write()
        c = mount(recording, writable=True)
        assert c.filesystem.filesystem_type == "CPM" and c.write_block_reason
        assert not c.driver._recording_writable
        with pytest.raises(PermissionError):
            c.write_file("/TEST.BIN", b"x" * 128)


def test_cpm_preserves_unused_trailer_bytes_outside_reserved_tracks(mount, writes):
    raw = (RESOURCES / LIFE).read_bytes()
    recording = MITSRecording("mits.8", raw[: 77 * 32 * 137])
    c = mount(recording, writable=True)

    def alter_unused_byte(fs):
        driver = fs.disk.driver
        driver.image_data[64 * 137 + 136] ^= 1
        driver.dirty = True

    with pytest.raises(OSError, match="boundaries"):
        c._mutate(alter_unused_byte)
    assert not writes and c.driver.image_data == recording.data


@pytest.mark.parametrize("fmt,count", [("mits.8", 77 * 32), ("mits.mini", 35 * 16)])
def test_unknown_frames_export_exactly_and_leave_the_capture_open(
    tmp_path, mount, fmt, count
):
    recording = MITSRecording(fmt, b"\x80" * (137 * count))
    c = mount(recording, writable=True)
    original = c.driver
    assert c.write_block_reason and c.filesystem is None
    assert c.disk.inspect_sector(count - 1).info.flags
    target = tmp_path / "unknown.dsk"
    assert c.export_disk(str(target), "MITS_DSK")
    assert c.driver is original
    assert c.write_block_reason
    assert target.read_bytes() == recording.data
    with pytest.raises(OSError, match="did not reopen"):
        c._check_mits_copy(target, recording)
    with pytest.raises(ValueError):
        recording.validate_for_write()


@pytest.mark.parametrize("issue", ["cancel", "truncated", "changed"])
def test_recovery_export_never_overwrites_on_failure(
    tmp_path, mount, monkeypatch, issue
):
    recording = MITSRecording("mits.mini", b"\x80" * (137 * 35 * 16))
    c = mount(recording)
    target = tmp_path / "unknown.dsk"
    target.write_bytes(b"existing")
    if issue == "cancel":
        cancel = iter((False, True))
        assert not c.export_disk(
            str(target), "MITS_DSK", is_cancelled=lambda: next(cancel)
        )
    else:

        def save_bad_data(recording, staged):
            staged.write_bytes(
                recording.data[:-1] + (b"" if issue == "truncated" else b"\x81")
            )

        monkeypatch.setattr(MITSRecording, "save", save_bad_data)
        with pytest.raises(OSError, match="differ"):
            c.export_disk(str(target), "MITS_DSK")
    assert target.read_bytes() == b"existing"
    assert MITSRecording.from_driver(c.driver) == recording


def test_confirmed_bios_keeps_unnamed_allocations_read_only(mount, tmp_path):
    """An all-space active extent once led to a shorter, wrong-skew directory."""
    from fatfloppy.core.filesystems.cpm_fs import CPMFilesystem

    disk = tmp_path / "test.dsk"
    raw = bytearray((RESOURCES / LIFE).read_bytes()[: 77 * 32 * 137])
    disk.write_bytes(raw)
    ref = DiskController()
    assert ref.open_disk(str(disk))
    files = {i["name"]: ref.read_file(i["path"]) for i in ref.list_directory_strict()}
    blocks = ref.filesystem.get_allocated_units()
    ref.close_disk()
    # Keep CONFIG.COM's three allocation blocks and its nonzero length.
    sector = 64 * 137
    name = sector + 3 + 32 + 1
    assert raw[name : name + 11] == b"CONFIG  COM"
    files.pop("CONFIG.COM")
    raw[name : name + 11] = b" " * 11
    raw[sector + 132] = (
        sum(raw[sector + 3 : sector + 131]) + 1 - raw[sector + 2]
    ) % 256
    disk.write_bytes(raw)
    capture = MITSRecording("mits.8", bytes(raw))
    capture.validate_for_write()
    try:
        assert ref.open_disk(str(disk))
        for c in (ref, mount(capture, writable=True)):
            assert "unnamed" in c.write_block_reason
            assert not c.filesystem.inferred_layouts
            assert c.filesystem.get_allocated_units() == blocks
            assert {
                i["name"]: c.read_file(i["path"]) for i in c.list_directory_strict()
            } == files
            with pytest.raises(PermissionError):
                c.import_file("/", "NEW.TXT", b"test")
            assert not c.filesystem.has_consistent_file_allocations(bios_confirmed=True)
            # Guessing from geometry alone must still reject an empty name.
            unconfirmed = CPMFilesystem(
                c.disk, config=mits_profile("mits.8", False).filesystem_config
            )
            assert unconfirmed.get_validity_score() == 0
    finally:
        ref.close_disk()
    assert disk.read_bytes() == raw
