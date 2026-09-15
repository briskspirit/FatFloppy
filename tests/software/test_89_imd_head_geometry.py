"""Read/write every head using independently encoded IMD track records."""

from collections import Counter

import pytest

from fatfloppy.core.drivers.imd import IMDImageDriver


def _image(tracks):
    """tracks[(c, h)] = (mode, physical ID order, per-sector sizes)."""
    raw = bytearray(b"IMD 1.18: asymmetric tracks\x1a")
    expected = {}
    for (cylinder, head), (mode, ids, sizes) in tracks.items():
        variable = len(set(sizes)) != 1
        code = 255 if variable else sizes[0].bit_length() - 8
        raw.extend((mode, cylinder, head, len(ids), code))
        raw.extend(ids)
        if variable:
            for size in sizes:
                raw.extend(size.to_bytes(2, "little"))
        for sector_id, size in zip(ids, sizes):
            payload = bytes(
                (cylinder * 41 + head * 31 + sector_id * 7 + i) % 256
                for i in range(size)
            )
            expected[cylinder, head, sector_id] = payload
            raw.append(1)
            raw.extend(payload)
    return bytes(raw), expected


def _records(raw):
    """Decode stored payloads independently, including compressed writes."""
    offset = raw.index(b"\x1a") + 1
    expected = {}
    tracks = {}
    while offset < len(raw):
        mode, cylinder, head, count, code = raw[offset : offset + 5]
        offset += 5
        ids = list(raw[offset : offset + count])
        offset += count
        assert not head & 0xC0
        if code == 255:
            sizes = [
                int.from_bytes(raw[offset + i * 2 : offset + i * 2 + 2], "little")
                for i in range(count)
            ]
            offset += count * 2
        else:
            sizes = [128 << code] * count
        tracks[cylinder, head] = (mode, ids, sizes)
        for sector_id, size in zip(ids, sizes):
            kind = raw[offset]
            offset += 1
            assert kind in (1, 2)
            stored_size = size if kind == 1 else 1
            payload = raw[offset : offset + stored_size]
            offset += stored_size
            expected[cylinder, head, sector_id] = (
                payload if kind == 1 else payload * size
            )
    return tracks, expected


def _tracks(case):
    tracks = {(c, h): (5, [3, 1, 2], [128] * 3) for c in range(4) for h in range(2)}
    for cylinder in range(4):
        if case == "ids":
            tracks[cylinder, 0] = (5, [2, 0, 1], [128] * 3)
            tracks[cylinder, 1] = (5, [12, 10, 11], [128] * 3)
        elif case == "count":
            tracks[cylinder, 1] = (5, [4, 2, 5, 1, 3], [128] * 5)
        elif case == "size":
            tracks[cylinder, 1] = (5, [3, 1, 2], [512] * 3)
        elif case == "mode":
            tracks[cylinder, 1] = (0, [3, 1, 2], [128] * 3)
        elif case == "variable_size":
            tracks[cylinder, 1] = (5, [12, 10, 11], [512, 128, 256])
        elif case == "head1_change" and cylinder >= 2:
            tracks[cylinder, 1] = (3, [12, 10, 11], [256] * 3)
    if case == "missing_head0":
        del tracks[0, 0]
    elif case == "missing_head1":
        del tracks[1, 1]
    elif case == "head1_only":
        tracks = {key: value for key, value in tracks.items() if key[1] == 1}
    return tracks


@pytest.mark.parametrize(
    "case",
    [
        "uniform",
        "ids",
        "count",
        "size",
        "mode",
        "variable_size",
        "head1_change",
        "missing_head0",
        "missing_head1",
        "head1_only",
    ],
)
def test_each_head_preserves_its_geometry_and_all_sector_payloads(tmp_path, case):
    tracks = _tracks(case)
    original, expected = _image(tracks)
    path = tmp_path / f"{case}.imd"
    path.write_bytes(original)
    driver = IMDImageDriver(str(path))
    geometry = driver.physical_format
    coverage = Counter(
        (c, h)
        for tf in geometry.track_formats
        for c in range(tf.track_start, tf.track_end + 1)
        for h in range(tf.head_start, tf.head_end + 1)
    )
    # Missing tracks stay absent, and no head's range overlaps another group.
    assert coverage == Counter(dict.fromkeys(tracks, 1))
    mode_properties = {0: (500, "FM"), 3: (500, "MFM"), 5: (250, "MFM")}
    for (cylinder, head), (mode, ids, sizes) in tracks.items():
        tf = geometry.get_track_format(cylinder, head)
        assert tf.sectors_per_track == len(ids)
        assert (tf.rate, tf.encoding) == mode_properties[mode]
        assert tf.sector_translation_table == sorted(ids)
        if len(set(sizes)) == 1:
            assert tf.bytes_per_sector == sizes[0]
        for logical, sector_id in enumerate(sorted(ids)):
            assert (
                driver.read_sector(cylinder, head, logical)
                == expected[cylinder, head, sector_id]
            )
    # Exercise both ordinary and variable-length head 1 writes. Check raw
    # physical identity as well as a fresh application reader after flush.
    for cylinder, head in tracks:
        if head != 1:
            continue
        sector_id = max(tracks[cylinder, head][1])
        logical = sorted(tracks[cylinder, head][1]).index(sector_id)
        replacement = b"X" * len(expected[cylinder, head, sector_id])
        driver.write_sector(cylinder, head, logical, replacement)
        expected[cylinder, head, sector_id] = replacement
    driver.flush()
    stored_tracks, stored_payloads = _records(path.read_bytes())
    assert stored_tracks == tracks
    assert stored_payloads == expected
    reopened = IMDImageDriver(str(path))
    for (cylinder, head), (_mode, ids, _sizes) in tracks.items():
        for logical, sector_id in enumerate(sorted(ids)):
            assert (
                reopened.read_sector(cylinder, head, logical)
                == expected[cylinder, head, sector_id]
            )


def test_identical_heads_and_cylinders_share_one_geometry_group(tmp_path):
    path = tmp_path / "uniform.imd"
    raw, _expected = _image(_tracks("uniform"))
    path.write_bytes(raw)
    formats = IMDImageDriver(str(path)).physical_format.track_formats
    assert len(formats) == 1
    tf = formats[0]
    assert (tf.track_start, tf.track_end, tf.head_start, tf.head_end) == (0, 3, 0, 1)


def test_rotational_record_order_does_not_split_logical_geometry(tmp_path):
    tracks = _tracks("uniform")
    tracks[1, 0] = (5, [2, 3, 1], [128] * 3)
    path = tmp_path / "rotation.imd"
    raw, expected = _image(tracks)
    path.write_bytes(raw)
    driver = IMDImageDriver(str(path))
    assert len(driver.physical_format.track_formats) == 1
    for (cylinder, head), (_mode, ids, _sizes) in tracks.items():
        for logical, sector_id in enumerate(sorted(ids)):
            assert (
                driver.read_sector(cylinder, head, logical)
                == expected[cylinder, head, sector_id]
            )
