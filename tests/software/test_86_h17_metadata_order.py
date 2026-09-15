"""F27: physical SecM record order must not redirect logical sector I/O."""

import struct

import pytest

from fatfloppy.core.drivers.h17 import H17ImageDriver

from .h17_fixtures import blocks, make_v2, read_all


@pytest.mark.parametrize("tracks,sides", [(40, 1), (40, 2), (80, 2)])
@pytest.mark.parametrize("interleaved", [False, True])
def test_metadata_order_preserves_every_sector_and_write_location(
    tmp_path, tracks, sides, interleaved
):
    kwargs = {} if interleaved else {"order": tuple(range(10))}
    image, payload = make_v2(tracks, sides, **kwargs)
    path = tmp_path / "ordered.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    assert read_all(driver, tracks, sides) == payload

    cylinder, head, sector = tracks - 1, sides - 1, 1
    replacement = b"changed".ljust(256, b"!")
    driver.write_sector(cylinder, head, sector, replacement)
    driver.flush()
    index = (cylinder * sides + head) * 10 + sector
    expected = payload[: index * 256] + replacement + payload[(index + 1) * 256 :]
    after = path.read_bytes()
    assert blocks(after)[b"H8DB"][1] == expected
    assert blocks(after)[b"Xtra"] == blocks(image)[b"Xtra"]
    assert read_all(H17ImageDriver(str(path)), tracks, sides) == expected


def test_recorded_bad_header_cannot_redirect_a_sector(tmp_path):
    image, payload = make_v2()
    image = bytearray(image)
    record = blocks(image)[b"SecM"][0] + 2 * 16  # physical record 2 -> logical 1
    image[record + 4] = 0x06  # captured wrong track and sector header
    image[record + 7 : record + 9] = bytes([79, 255])
    path = tmp_path / "recorded-header-error.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    assert driver.read_sector(0, 0, 1) == payload[256:512]
    replacement = b"correct location".ljust(256, b".")
    driver.write_sector(0, 0, 1, replacement)
    driver.flush()
    after = path.read_bytes()
    assert blocks(after)[b"H8DB"][1] == payload[:256] + replacement + payload[512:]
    assert after[record + 4 : record + 11] == image[record + 4 : record + 11]


@pytest.mark.parametrize("offset", [0, 257, 256 + 400 * 256, 256 + 10 * 256])
def test_invalid_metadata_offset_cannot_address_other_data(tmp_path, offset):
    image, _ = make_v2()
    image = bytearray(image)
    record = blocks(image)[b"SecM"][0]
    image[record : record + 4] = struct.pack(">I", offset)
    path = tmp_path / "invalid-offset.h17disk"
    path.write_bytes(image)
    with pytest.raises(ValueError, match="metadata.*offset|offset.*metadata"):
        H17ImageDriver(str(path))
    assert path.read_bytes() == image


def test_duplicate_metadata_offset_is_rejected(tmp_path):
    image, _ = make_v2()
    image = bytearray(image)
    record = blocks(image)[b"SecM"][0]
    image[record + 16 : record + 20] = image[record : record + 4]
    path = tmp_path / "duplicate-offset.h17disk"
    path.write_bytes(image)
    with pytest.raises(ValueError, match="[Dd]uplicate.*metadata"):
        H17ImageDriver(str(path))
