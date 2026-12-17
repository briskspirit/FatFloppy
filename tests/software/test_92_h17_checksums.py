"""F33: encoded checksums follow intentional data edits, not archival reads."""

import pytest

from fatfloppy.core.drivers.h17 import H17ImageDriver

from .h17_fixtures import blocks, checksum, make_draft, make_v2


def fixture(version):
    if version == "draft":
        image, locations = make_draft()
        checksums = {key: value + 256 for key, value in locations.items()}
    else:
        image, _ = make_v2(sides=2)
        metadata_offset, metadata = blocks(image)[b"SecM"]
        locations, checksums = {}, {}
        for index in range(800):
            record = metadata[index * 16 : (index + 1) * 16]
            position = int.from_bytes(record[:4], "big")
            track, sector = divmod((position - 256) // 256, 10)
            cylinder, head = divmod(track, 2)
            key = cylinder, head, sector
            locations[key] = position
            checksums[key] = metadata_offset + index * 16 + 11
    for key, position in locations.items():
        assert image[checksums[key]] == checksum(image[position : position + 256])
    return image, locations, checksums


@pytest.mark.parametrize("version", ["draft", "v2"])
@pytest.mark.parametrize("last_sector", [False, True])
def test_edit_updates_only_payload_and_its_encoded_checksum(
    tmp_path, version, last_sector
):
    image, locations, checksums = fixture(version)
    key = max(locations) if last_sector else (0, 0, 1)
    # Preserve a separate historical bad checksum rather than normalizing it.
    image = bytearray(image)
    image[checksums[(0, 0, 3)]] ^= 0x55
    path = tmp_path / "checksum.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    position = locations[key]
    original = bytes(image[position : position + 256])
    assert driver.read_sector(*key) == original
    replacement = bytes([original[0] ^ 1]) + original[1:]
    assert checksum(original) != checksum(replacement)
    driver.write_sector(*key, replacement)
    driver.flush()

    after = path.read_bytes()
    assert after[checksums[key]] == checksum(replacement)
    expected = bytearray(image)
    expected[position : position + 256] = replacement
    expected[checksums[key]] = checksum(replacement)
    only_expected_bytes_changed = after == expected
    assert only_expected_bytes_changed
    reopened = H17ImageDriver(str(path))
    assert reopened.read_sector(*key) == replacement
    assert reopened.sector_metadata[key].data_checksum == checksum(replacement)
    assert driver.sector_metadata[key].data_checksum == checksum(replacement)


@pytest.mark.parametrize("version", ["draft", "v2"])
def test_failed_checksum_save_preserves_original_and_can_retry(
    tmp_path, monkeypatch, version
):
    image, locations, checksums = fixture(version)
    path = tmp_path / "retry.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    key = (0, 0, 1)
    position = locations[key]
    old = image[position : position + 256]
    replacement = bytes([old[0] ^ 1]) + old[1:]
    driver.write_sector(*key, replacement)

    def fail_write(*_args):
        raise OSError("injected atomic failure")

    with monkeypatch.context() as patch:
        patch.setattr("fatfloppy.core.drivers.h17.atomic_write", fail_write)
        with pytest.raises(OSError):
            driver.flush()
    assert path.read_bytes() == image
    assert driver.dirty
    assert driver.read_sector(*key) == replacement
    assert driver.sector_metadata[key].data_checksum == checksum(old)
    driver.flush()
    assert path.read_bytes()[checksums[key]] == checksum(replacement)
    assert not driver.dirty


@pytest.mark.parametrize("scheme", ["cpm", "hdos"])
def test_created_image_has_valid_header_and_data_checksums(tmp_path, scheme):
    path = tmp_path / "new.h17disk"
    driver = H17ImageDriver(str(path))
    driver.format_h17(tracks=80, sides=2, scheme=scheme, hdos_volume=42)
    driver.write_sector(79, 1, 9, b"\x01" + bytes(255))
    driver.flush()
    image = path.read_bytes()
    metadata = blocks(image)[b"SecM"][1]
    for index in range(1600):
        record = metadata[index * 16 : (index + 1) * 16]
        position = int.from_bytes(record[:4], "big")
        assert record[9] == checksum(record[6:9]), index
        assert record[11] == checksum(image[position : position + 256]), index


@pytest.mark.parametrize("version", ["draft", "v2"])
def test_no_edit_does_not_repair_historical_checksum_errors(tmp_path, version):
    image, locations, checksums = fixture(version)
    image = bytearray(image)
    image[checksums[(0, 0, 1)]] ^= 0x55
    path = tmp_path / "archival.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    for key, position in locations.items():
        assert driver.read_sector(*key) == image[position : position + 256]
    driver.flush()
    assert path.read_bytes() == image


def test_edited_sector_preserves_historical_capture_status(tmp_path):
    image, locations, checksums = fixture("v2")
    image = bytearray(image)
    key = (0, 0, 1)
    status_offset = checksums[key] - 7
    image[status_offset] = 0x22  # original capture: wrong track + bad data checksum
    image[checksums[key]] ^= 1
    path = tmp_path / "capture-status.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    replacement = b"new payload".ljust(256, b".")
    driver.write_sector(*key, replacement)
    driver.flush()
    after = path.read_bytes()
    assert after[checksums[key]] == checksum(replacement)
    assert after[status_offset] == 0x22
    expected = bytearray(image)
    expected[locations[key] : locations[key] + 256] = replacement
    expected[checksums[key]] = checksum(replacement)
    only_expected_bytes_changed = after == expected
    assert only_expected_bytes_changed


def test_missing_draft_checksum_cannot_overwrite_another_record(tmp_path):
    image, locations = make_draft(include_checksum=False)
    key = (0, 0, 1)
    path = tmp_path / "missing-checksum.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    assert driver.read_sector(*key) == image[locations[key] : locations[key] + 256]
    replacement = b"pending".ljust(256, b"!")
    driver.write_sector(*key, replacement)
    with pytest.raises(OSError, match="checksum location"):
        driver.flush()
    assert driver.dirty
    assert driver.read_sector(*key) == replacement
    assert path.read_bytes() == image


def test_later_checksumless_draft_record_cannot_reuse_an_earlier_checksum(tmp_path):
    original, _ = make_draft()
    later, _ = make_draft(include_checksum=False)
    # An additional Data block is accepted by the existing recovery parser.
    # Its later records replace the earlier CHS entries but have no checksum.
    image = original + later[15:]  # omit later file header and DskF block
    path = tmp_path / "duplicate-records.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    driver.write_sector(0, 0, 1, b"pending".ljust(256, b"!"))
    with pytest.raises(OSError, match="checksum location"):
        driver.flush()
    assert driver.dirty
    assert path.read_bytes() == image


def test_read_only_dskf_protects_data_and_metadata(tmp_path):
    data, _ = make_v2()
    image = bytearray(data)
    image[blocks(data)[b"DskF"][0] + 2] = 1
    path = tmp_path / "read-only.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    assert driver.read_only
    assert driver.read_sector(0, 0, 0) == image[256:512]
    for operation in (
        lambda: driver.write_sector(0, 0, 0, bytes(256)),
        lambda: driver.set_disk_label("change"),
        lambda: driver.set_disk_comment("changed"),
        lambda: driver.set_sector_volume(0, 0, 0, 7),
        lambda: driver.apply_volume_scheme("hdos", 22),
    ):
        with pytest.raises(PermissionError, match="read-only"):
            operation()
        assert not driver.dirty
    driver.dirty = True
    with pytest.raises(PermissionError, match="read-only"):
        driver.flush()
    assert path.read_bytes() == image
