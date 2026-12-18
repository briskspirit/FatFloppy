"""Raw MITS DOS and Disk BASIC frame tests independent of filesystem plugins.

Based on Altair BASIC 4.1 Appendix H (pp. 118–119) and the Mini-Disk
addendum. No generated image here relies on the application's CP/M writer.
"""

from pathlib import Path

import pytest

from fatfloppy.core.drivers.mits_dsk import MITSDSKDriver, valid_native_data_frame
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat


def boot(track):
    # The memory address and unused tail are outside the payload checksum.
    data = bytes(range(128))
    return bytes((128 + track, 0, 94)) + data + bytes((255, sum(data) & 255)) + bytes(4)


def record(track, sector):
    # 72 is a legal file number. Restricting it to 0/1 as on CP/M would
    # wrongly mark most of the archived Games on 300-5-F disk damaged.
    body = bytes((72, 128, 6, 1)) + bytes(range(128))
    header = bytes((128 + track, sector)) + body[:2] + bytes((sum(body) & 255,))
    return header + body[2:] + b"\xff\x78"


def open_image(path, spt, prefix, extra=None):
    tracks = 35 if spt == 16 else 77
    raw = bytearray(tracks * spt * 137)
    raw[: len(prefix)] = prefix
    for (track, slot), frame in (extra or {}).items():
        offset = (track * spt + slot) * 137
        raw[offset : offset + 137] = frame
    path.write_bytes(raw)
    driver = MITSDSKDriver(str(path))
    tf = TrackFormat(0, tracks - 1, 0, 0, spt, "FM", 250, id_start=0)
    driver.set_physical_format(PhysicalFormat(tracks, 1, 360, False, 128, [tf]))
    return driver


@pytest.mark.parametrize("spt,reserved", [(32, 6), (16, 12), (16, 0)])
def test_native_payload_and_frame_access_are_read_only(tmp_path, spt, reserved):
    path = tmp_path / "native.img"
    first = boot(0) * spt if reserved else b"".join(record(0, s) for s in range(16))
    slot = 17 if spt == 32 else 1
    frame = record(reserved, 1)
    driver = open_image(path, spt, first, {(reserved, slot): frame})
    before = path.read_bytes()
    assert driver.validate_for_opening(str(path)) == (True, None)
    assert driver.native_framing and driver.system_tracks == reserved
    assert driver.read_only and not driver.supports_in_place_formatting
    assert driver.read_frame(reserved, slot) == frame
    assert driver.read_sector(reserved, 0, slot) == bytes(range(128))
    assert driver.read_sector(0, 0, 0) == bytes(range(128))
    assert not driver.describe_sector(0, 0, 0).flags
    info = driver.describe_sector(reserved, 0, slot)
    assert not info.flags
    assert "file #72" in info.detail and "next 6/1" in info.detail
    with pytest.raises(PermissionError):
        driver.write_sector(0, 0, 0, bytes(128))
    with pytest.raises(PermissionError):
        driver.initialize_new_image()
    with pytest.raises(OSError, match="file links"):
        driver.validate_conversion_source()
    with pytest.raises(OSError):
        driver.read_frame(-1, 0)
    with pytest.raises(OSError):
        driver.read_frame(0, spt)
    driver.flush()
    assert path.read_bytes() == before


@pytest.mark.parametrize("index", [0, 1, 2, 3, 4, 5, 6, 65, 135])
def test_native_header_links_payload_and_stop_are_checked(tmp_path, index):
    frame = bytearray(record(6, 17))
    assert valid_native_data_frame(frame, 6, 17)
    frame[index] ^= 1
    assert not valid_native_data_frame(frame, 6, 17)
    driver = open_image(tmp_path / "bad.dsk", 32, boot(0) * 32, {(6, 1): frame})
    assert driver.describe_sector(6, 0, 1).flags == {"damaged"}
    assert driver.read_sector(6, 0, 1) == frame[7:135]


def test_partial_boot_image_uses_both_frame_types(tmp_path):
    driver = open_image(
        tmp_path / "mixed.dsk",
        32,
        boot(0) * 32,
        {(5, 1): record(5, 17), (6, 0): boot(6)},
    )
    for track, slot in ((5, 1), (6, 0)):
        assert driver.read_sector(track, 0, slot) == bytes(range(128))
        assert not driver.describe_sector(track, 0, slot).flags


def test_relocated_boot_requires_independent_data_track(tmp_path):
    path = tmp_path / "offset.dsk"
    first = boot(5) * 16
    driver = open_image(path, 16, first)
    assert not driver.validate_for_opening(str(path))[0]
    driver = open_image(path, 16, first, {(12, s): record(12, s) for s in range(16)})
    assert driver.validate_for_opening(str(path))[0]
    assert driver.system_tracks == 12
    # The load image checksum is valid but the recorded track ID disagrees.
    assert driver.describe_sector(0, 0, 0).flags == {"damaged"}


@pytest.mark.parametrize("spt,reserved", [(32, 6), (16, 12), (16, 0)])
def test_missing_first_track_uses_independent_frame_evidence(tmp_path, spt, reserved):
    path = tmp_path / "missing-first-track.dsk"
    frames = {
        (1, slot): boot(1) if reserved else record(1, slot) for slot in range(spt)
    }
    assert not open_image(path, spt, b"", frames).native_framing
    frames.update({(12, slot): record(12, (slot * 17) % spt) for slot in range(spt)})
    driver = open_image(path, spt, b"", frames)
    assert driver.validate_for_opening(str(path))[0]
    assert driver.native_framing and driver.system_tracks == reserved
    assert driver.describe_sector(0, 0, 0).flags == {"damaged"}
    assert not driver.describe_sector(1, 0, 0).flags
    assert driver.read_sector(1, 0, 0) == bytes(range(128))


@pytest.mark.parametrize("spt,reserved", [(32, 6), (16, 12)])
def test_later_boot_tracks_protect_native_images_with_two_lost_tracks(
    tmp_path, spt, reserved
):
    path = tmp_path / "lost-boot.dsk"
    frames = {(2, slot): boot(2) for slot in range(spt)}
    assert not open_image(path, spt, b"", frames).native_framing
    # Empty, checksummed sectors on tracks 6, 20 and 40 of an 8" disk
    # also satisfy the usual CP/M sample. Native boot evidence must win.
    for track in [6, 12, 20, 40] if spt == 32 else [12]:
        for slot in range(spt):
            frames[track, slot] = (
                bytes([128 + track, (slot * 17) % spt]) + bytes(133) + b"\xff\0"
            )
    driver = open_image(path, spt, b"", frames)
    assert driver.validate_for_opening(str(path))[0]
    assert driver.native_framing and driver.system_tracks == reserved
    with pytest.raises(PermissionError):
        driver.write_sector(12, 0, 0, bytes(128))


@pytest.mark.parametrize("spt,directory", [(32, 70), (16, 34)])
def test_data_only_recovery_requires_a_matching_directory_link(
    tmp_path, spt, directory
):
    path = tmp_path / "lost-data.dsk"
    # The first directory entry points to track 25, sector 8.
    entry = b"PROGRAM " + bytes([25, 8, 2]) + bytes(5) + b"\xff"
    header = bytearray(137)
    header[0] = 128 + directory
    header[7 : 7 + len(entry)] = entry
    header[4] = sum(entry) & 255
    header[135] = 255
    frames = {(12, s): record(12, (s * 17) % spt) for s in range(spt)}
    frames[directory, 0] = header
    target = bytearray(record(25, 8))
    frames[25, 8] = target
    assert not open_image(path, spt, b"", frames).native_framing
    target[2] = 1
    target[4] = 0
    target[4] = sum(target[2:135]) & 255
    driver = open_image(path, spt, b"", frames)
    assert driver.validate_for_opening(str(path))[0]
    assert driver.native_framing and driver.system_tracks == (6 if spt == 32 else 0)
    assert driver.read_only


@pytest.mark.parametrize(
    "name,spt", [("cpm22at11_mini_5inch", 16), ("lifeboat_cpm22_8inch", 32)]
)
def test_missing_boot_tracks_do_not_turn_cpm_into_native(tmp_path, name, spt):
    raw = (Path(__file__).parents[1] / "resources/mits" / f"{name}.dsk").read_bytes()
    path = tmp_path / "damaged-cpm.dsk"
    lost = 2 * spt * 137
    path.write_bytes(bytes(lost) + raw[lost:])
    assert not MITSDSKDriver(str(path)).native_framing


def test_repeated_header_does_not_identify_a_disk(tmp_path):
    path = tmp_path / "fake.dsk"
    driver = open_image(path, 16, record(0, 0) * 16)
    assert not driver.validate_for_opening(str(path))[0]
    assert not driver.native_framing


@pytest.mark.parametrize("stale", [1, 8, 16])
def test_cpm_mini_with_data_frames_in_boot_track_stays_cpm(tmp_path, stale):
    source = Path(__file__).parents[1] / "resources/mits/cpm22at11_mini_5inch.dsk"
    path = tmp_path / "mixed.dsk"
    # Track 12 uses the same addresses and checksums as native data frames.
    # The second boot track still establishes the CP/M system area.
    prefix = b"".join(record(0, slot) for slot in range(stale))
    path.write_bytes(prefix + source.read_bytes()[len(prefix) :])
    driver = MITSDSKDriver(str(path))
    if stale <= 8:
        assert driver.validate_for_opening(str(path))[0]
    assert not driver.native_framing and not driver.read_only
    assert driver.system_tracks == 4


@pytest.mark.parametrize("tracks,spt,pad", [(77, 32, 96), (35, 16, 80)])
def test_reject_incomplete_or_extra_frames_before_boot_probe(
    tmp_path, tracks, spt, pad
):
    # A truncated 8" image still has enough checksum-valid boot sectors
    # to fool a mini probe if it accepts any size above its lower bound.
    path = tmp_path / "size.dsk"
    driver = open_image(path, spt, boot(0) * spt)
    full = path.read_bytes()
    path.write_bytes(full + bytes([26]) * pad)
    assert driver.validate_for_opening(str(path))[0]
    assert len(MITSDSKDriver(str(path)).image_data) == tracks * spt * 137
    for invalid in (full[:-1], full + bytes(137), full + bytes(len(full))):
        path.write_bytes(invalid)
        assert not driver.validate_for_opening(str(path))[0]
        with pytest.raises(ValueError, match="image size"):
            MITSDSKDriver(str(path))
