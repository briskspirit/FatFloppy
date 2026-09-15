"""F32: created H17 v2 images obey the external byte-level format."""

import pytest

from fatfloppy.core.drivers.h17 import H17ImageDriver

from .h17_fixtures import blocks, read_all


@pytest.mark.parametrize("tracks,sides", [(40, 1), (40, 2), (80, 1), (80, 2)])
def test_new_image_uses_three_ascii_version_digits(tmp_path, tracks, sides):
    path = tmp_path / "header.h17disk"
    driver = H17ImageDriver(str(path))
    driver.format_h17(tracks=tracks, sides=sides)
    driver.flush()
    assert path.read_bytes()[:8] == b"H17D200\xff"


@pytest.mark.parametrize("tracks,sides", [(40, 1), (40, 2), (80, 1), (80, 2)])
def test_independent_fixed_offset_reader_sees_complete_payload(tmp_path, tracks, sides):
    path = tmp_path / "payload.h17disk"
    driver = H17ImageDriver(str(path))
    driver.format_h17(tracks=tracks, sides=sides)
    expected = bytearray(tracks * sides * 10 * 256)
    for cylinder, head, sector in [
        (0, 0, 0),
        (2, sides - 1, 4),
        (tracks - 1, sides - 1, 9),
    ]:
        replacement = bytes([cylinder, head, sector]) + bytes(range(253))
        driver.write_sector(cylinder, head, sector, replacement)
        index = (cylinder * sides + head) * 10 + sector
        expected[index * 256 : (index + 1) * 256] = replacement
    driver.flush()
    raw = path.read_bytes()
    assert raw[248:252] == b"H8DB"
    assert int.from_bytes(raw[252:256], "big") == len(expected)
    all_payload_matches = raw[256 : 256 + len(expected)] == expected
    assert all_payload_matches
    metadata = blocks(raw)[b"SecM"][1]
    for index in range(tracks * sides * 10):
        assert (
            int.from_bytes(metadata[index * 16 : index * 16 + 4], "big")
            == 256 + index * 256
        )
    assert read_all(H17ImageDriver(str(path)), tracks, sides) == expected


def test_long_unicode_metadata_does_not_displace_h8db(tmp_path):
    path = tmp_path / "long-label.h17disk"
    driver = H17ImageDriver(str(path))
    label = "Disk label 🖫 " * 60
    comment = "Archival comment café " * 100
    driver.format_h17(label=label, comment=comment)
    driver.flush()
    raw = path.read_bytes()
    assert raw[248:252] == b"H8DB"
    parsed = blocks(raw)
    assert parsed[b"H8DB"][0] == 256
    assert parsed[b"Labl"][1].decode("utf-8") == label
    assert parsed[b"Comm"][1].decode("utf-8") == comment
    reopened = H17ImageDriver(str(path))
    assert reopened.get_disk_label() == label
    assert reopened.get_disk_comment() == comment
