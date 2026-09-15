"""F36: independently encoded TD0 tracks remain reachable on every head."""

from collections import Counter

import pytest

from fatfloppy.core.drivers.teledisk import TD0ImageDriver


def _crc(data):
    """TD0 CRC: MSB-first polynomial A097, initial value zero."""
    result = 0
    for byte in data:
        result ^= byte << 8
        for _ in range(8):
            result = ((result << 1) ^ (0xA097 if result & 0x8000 else 0)) & 0xFFFF
    return result


def _image(tracks, method, rate=0, flags=None):
    """Encode standard TD0 framing, CRCs, and all three sector encodings."""
    header = b"TD" + bytes([0, 0, 21, rate, 3, 0, 0, 2])
    raw = bytearray(header + _crc(header).to_bytes(2, "little"))
    expected = {}
    for (cylinder, head), (fm, ids, sizes) in tracks.items():
        track_header = bytes([len(ids), cylinder, head | (0x80 if fm else 0)])
        raw.extend(track_header + bytes([_crc(track_header) & 255]))
        for sector_id, size in zip(ids, sizes):
            pair = bytes([(cylinder * 41 + head * 31 + sector_id * 7) % 256, 0xA5])
            payload = pair * (size // 2)
            sector_flags = (flags or {}).get((cylinder, head, sector_id), 0)
            raw.extend(
                bytes(
                    [
                        cylinder,
                        head,
                        sector_id,
                        size.bit_length() - 8,
                        sector_flags,
                        _crc(payload) & 255,
                    ]
                )
            )
            if sector_flags & 0x30:
                expected[cylinder, head, sector_id] = bytes(size)
                continue
            if method == 0:
                encoded = payload
            elif method == 1:
                encoded = (size // 2).to_bytes(2, "little") + pair
            else:
                remaining = size // 2
                encoded = bytearray()
                while remaining:
                    count = min(remaining, 255)
                    encoded.extend(bytes([1, count]) + pair)
                    remaining -= count
            raw.extend((len(encoded) + 1).to_bytes(2, "little"))
            raw.append(method)
            raw.extend(encoded)
            expected[cylinder, head, sector_id] = payload
    raw.append(255)
    return bytes(raw), expected


def _tracks(case):
    tracks = {(c, h): (False, [3, 1, 2], [128] * 3) for c in range(4) for h in range(2)}
    for cylinder in range(4):
        if case == "ids":
            tracks[cylinder, 0] = (False, [2, 0, 1], [128] * 3)
            tracks[cylinder, 1] = (False, [12, 10, 11], [128] * 3)
        elif case == "count":
            tracks[cylinder, 1] = (False, [4, 2, 5, 1, 3], [128] * 5)
        elif case == "size":
            tracks[cylinder, 1] = (False, [3, 1, 2], [512] * 3)
        elif case == "encoding":
            tracks[cylinder, 1] = (True, [3, 1, 2], [128] * 3)
        elif case == "variable_size":
            tracks[cylinder, 1] = (False, [12, 10, 11], [512, 128, 256])
        elif case == "head1_change" and cylinder >= 2:
            tracks[cylinder, 1] = (True, [12, 10, 11], [256] * 3)
    if case == "missing_head0":
        del tracks[0, 0]
    elif case == "missing_head1":
        del tracks[1, 1]
    elif case == "head1_only":
        tracks = {key: value for key, value in tracks.items() if key[1] == 1}
    elif case == "zero_head0":
        tracks[0, 0] = (False, [], [])
    return tracks


@pytest.mark.parametrize("method", [0, 1, 2], ids=["raw", "pattern", "rle"])
@pytest.mark.parametrize("rate", [0, 1, 2], ids=["250kbps", "300kbps", "500kbps"])
@pytest.mark.parametrize(
    "case",
    [
        "uniform",
        "ids",
        "count",
        "size",
        "encoding",
        "variable_size",
        "head1_change",
        "missing_head0",
        "missing_head1",
        "head1_only",
        "zero_head0",
    ],
)
def test_all_head_payloads_are_readable_with_exact_geometry(
    tmp_path, method, rate, case
):
    tracks = _tracks(case)
    original, expected = _image(tracks, method, rate)
    path = tmp_path / "heads.td0"
    path.write_bytes(original)
    driver = TD0ImageDriver(str(path))
    active_tracks = {key: value for key, value in tracks.items() if value[1]}
    coverage = Counter(
        (c, h)
        for tf in driver.physical_format.track_formats
        for c in range(tf.track_start, tf.track_end + 1)
        for h in range(tf.head_start, tf.head_end + 1)
    )
    assert coverage == Counter(dict.fromkeys(active_tracks, 1))
    for (cylinder, head), (fm, ids, sizes) in active_tracks.items():
        tf = driver.physical_format.get_track_format(cylinder, head)
        assert tf.sectors_per_track == len(ids)
        assert tf.encoding == ("FM" if fm else "MFM")
        assert tf.rate == [250, 300, 500][rate]
        assert tf.sector_translation_table == sorted(ids)
        if len(set(sizes)) == 1:
            assert tf.bytes_per_sector == sizes[0]
        for logical, sector_id in enumerate(sorted(ids)):
            assert (
                driver.read_sector(cylinder, head, logical)
                == expected[cylinder, head, sector_id]
            )
    for address in tracks.keys() - active_tracks.keys():
        with pytest.raises(ValueError, match="TrackFormat"):
            driver.read_sector(*address, 0)
    with pytest.raises(OSError, match="read-only"):
        driver.write_sector(0, 1, 0, bytes(128))
    driver.flush()
    assert path.read_bytes() == original
    reopened = TD0ImageDriver(str(path))
    for (cylinder, head), (_fm, ids, _sizes) in active_tracks.items():
        for logical, sector_id in enumerate(sorted(ids)):
            assert (
                reopened.read_sector(cylinder, head, logical)
                == expected[cylinder, head, sector_id]
            )


def test_symmetric_geometry_stays_compact_and_ignores_record_rotation(tmp_path):
    tracks = _tracks("uniform")
    tracks[1, 0] = (False, [2, 3, 1], [128] * 3)
    path = tmp_path / "rotation.td0"
    original, _expected = _image(tracks, 0)
    path.write_bytes(original)
    formats = TD0ImageDriver(str(path)).physical_format.track_formats
    assert len(formats) == 1
    tf = formats[0]
    assert (tf.track_start, tf.track_end, tf.head_start, tf.head_end) == (0, 3, 0, 1)


def test_head_specific_mapping_preserves_sector_status_handling(tmp_path):
    flags = {(0, 1, 10): 0x02, (0, 1, 11): 0x04, (0, 1, 12): 0x20}
    tracks = _tracks("ids")
    original, expected = _image(tracks, 2, flags=flags)
    path = tmp_path / "flags.td0"
    path.write_bytes(original)
    driver = TD0ImageDriver(str(path))
    assert driver.crc_error_sector_count == 1
    assert driver.deleted_dam_sector_count == 1
    assert driver.skipped_data_sector_count == 1
    for logical, sector_id in enumerate([10, 11, 12]):
        assert driver.read_sector(0, 1, logical) == expected[0, 1, sector_id]
