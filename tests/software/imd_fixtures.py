"""Independent metadata-container encoders and record-list byte oracles."""

import struct


def fat160_tracks():
    """Encode a healthy FAT12 volume with KEEP.TXT in the first data cluster."""
    raw = bytearray(40 * 8 * 512)
    raw[:11] = b"\xeb\x3c\x90AUDITFAT"
    struct.pack_into("<HBHBHHBHHH", raw, 11, 512, 1, 1, 2, 64, 320, 0xFE, 1, 8, 1)
    raw[510:512] = b"\x55\xaa"
    for fat_sector in (1, 2):
        raw[fat_sector * 512 : fat_sector * 512 + 5] = b"\xfe\xff\xff\xff\x0f"
    entry = bytearray(32)
    entry[:11] = b"KEEP    TXT"
    entry[11] = 0x20
    struct.pack_into("<H", entry, 26, 2)
    contents = b"stable keep"
    struct.pack_into("<I", entry, 28, len(contents))
    raw[3 * 512 : 3 * 512 + 32] = entry
    raw[7 * 512 : 7 * 512 + len(contents)] = contents
    tracks = [
        {
            "cylinder": cylinder,
            "ids": list(range(1, 9)),
            "payloads": [
                bytes(
                    raw[
                        (cylinder * 8 + sector) * 512 : (cylinder * 8 + sector + 1)
                        * 512
                    ]
                )
                for sector in range(8)
            ],
        }
        for cylinder in range(40)
    ]
    # These clusters are unallocated, but their captured records must survive
    # an unrelated edit to KEEP.TXT on the first track.
    tracks[-1]["payloads"][:3] = [b"A" * 512, b"B" * 512, b"C" * 512]
    return tracks


def encode_imd(tracks):
    raw = bytearray(b"IMD 1.18: independent fixture\r\n\x1a")
    for track in tracks:
        ids = track["ids"]
        sizes = [len(data) for data in track["payloads"]]
        code = sizes[0].bit_length() - 8 if len(set(sizes)) == 1 else 255
        head = track.get("head", 0)
        if "head_map" in track:
            head |= 0x40
        raw.extend([5, track["cylinder"], head, len(ids), code])
        raw.extend(ids)
        if "head_map" in track:
            raw.extend(track["head_map"])
        if code == 255:
            raw.extend(struct.pack("<" + "H" * len(ids), *sizes))
        for payload in track["payloads"]:
            raw.append(1)
            raw.extend(payload)
    return bytes(raw)


def decode_imd(raw):
    """Keep every recorded occurrence, including equal sector IDs."""
    offset = raw.index(b"\x1a") + 1
    tracks = []
    while offset < len(raw):
        mode, cylinder, head, count, code = raw[offset : offset + 5]
        offset += 5
        ids = list(raw[offset : offset + count])
        offset += count
        assert not head & 0x80
        head_map = list(raw[offset : offset + count]) if head & 0x40 else None
        if head & 0x40:
            offset += count
        if code == 255:
            sizes = struct.unpack("<" + "H" * count, raw[offset : offset + count * 2])
            offset += count * 2
        else:
            sizes = [128 << code] * count
        payloads = []
        for size in sizes:
            kind = raw[offset]
            offset += 1
            assert 0 <= kind <= 8
            if kind == 0:
                data = bytes(size)
            elif kind & 1:
                data = raw[offset : offset + size]
                offset += size
            else:
                data = raw[offset : offset + 1] * size
                offset += 1
            assert len(data) == size
            payloads.append(data)
        tracks.append(
            {
                "cylinder": cylinder,
                "head": head & 0x3F,
                "mode": mode,
                "ids": ids,
                "head_map": head_map,
                "payloads": payloads,
            }
        )
    assert offset == len(raw)
    return tracks


def _td0_crc(data):
    value = 0
    for byte in data:
        value ^= byte << 8
        for _ in range(8):
            value = ((value << 1) ^ (0xA097 if value & 0x8000 else 0)) & 65535
    return value


def encode_td0(payloads):
    header = b"TD" + bytes([0, 0, 21, 0, 3, 0, 0, 1])
    raw = bytearray(header + _td0_crc(header).to_bytes(2, "little"))
    track = bytes([len(payloads), 0, 0])
    raw.extend(track + bytes([_td0_crc(track) & 255]))
    for index, payload in enumerate(payloads):
        raw.extend(
            [0, 0, index + 1, len(payload).bit_length() - 8, 0, _td0_crc(payload) & 255]
        )
        raw.extend((len(payload) + 1).to_bytes(2, "little"))
        raw.append(0)
        raw.extend(payload)
    raw.append(255)
    return bytes(raw)
