"""Independent H17 v2 fixture encoding, per the format author's specification.

https://heathkit.garlanger.com/diskformats/h17disk-v2_0_0.pdf
No production serializer or sector-addressing helper is used here.
"""

import struct

ORDER = (0, 5, 1, 6, 2, 7, 3, 8, 4, 9)


def checksum(data):
    value = 0
    for byte in data:
        value ^= byte
        value = ((value << 1) | (value >> 7)) & 255
    return value


def block(name, data):
    return name + struct.pack(">I", len(data)) + data


def payload_for(tracks=40, sides=1):
    return b"".join(
        bytes([cylinder, head, sector]) + bytes(range(253))
        for cylinder in range(tracks)
        for head in range(sides)
        for sector in range(10)
    )


def make_v2(tracks=40, sides=1, order=ORDER, metadata=True):
    payload = payload_for(tracks, sides)
    prefix = b"H17D200\xff" + block(b"DskF", bytes([sides, tracks, 0]))
    prefix += block(b"Padd", bytes(248 - len(prefix) - 8))
    assert len(prefix) == 248
    image = prefix + block(b"H8DB", payload)
    if metadata:
        records = []
        for cylinder in range(tracks):
            for head in range(sides):
                for sector in order:
                    index = (cylinder * sides + head) * 10 + sector
                    data = payload[index * 256 : (index + 1) * 256]
                    records.append(
                        struct.pack(">I", 256 + index * 256)
                        + bytes(
                            [
                                0,
                                253,
                                0,
                                cylinder,
                                sector,
                                checksum(bytes([0, cylinder, sector])),
                                253,
                                checksum(data),
                            ]
                        )
                        + b"\x01\x00\x00\x00"
                    )
        image += block(b"SecM", b"".join(records))
    return image + block(b"Xtra", b"archival unknown block\x00\xff"), payload


def blocks(image):
    """Return raw block positions/data independently of the application parser."""
    result = {}
    position = 8
    while position < len(image):
        name = bytes(image[position : position + 4])
        size = int.from_bytes(image[position + 4 : position + 8], "big")
        data = image[position + 8 : position + 8 + size]
        assert len(data) == size
        result[name] = (position + 8, data)
        position += 8 + size
    assert position == len(image)
    return result


def read_all(driver, tracks=40, sides=1):
    return b"".join(
        driver.read_sector(cylinder, head, sector)
        for cylinder in range(tracks)
        for head in range(sides)
        for sector in range(10)
    )


def make_draft(include_checksum=True):
    """Independent draft framing: physical records include sync and checksums.

    Sector subheaders carry ID, physical position, error byte and BE data size.
    The leading gap deliberately allows the existing draft parser's tolerant
    sync search; payload/checksum offsets are taken from the bytes we construct.
    """
    payload = payload_for()
    prefix = b"H17D\x01\x00\x00" + b"\x00\x80\x00\x00\x00\x02\x01\x28"
    track_data = bytearray()
    offsets = {}
    sector_size = 350 if include_checksum else 276
    for cylinder in range(40):
        track_data += bytes([0x11, 0, cylinder]) + struct.pack(
            ">H", 10 * (5 + sector_size)
        )
        for position, sector in enumerate(ORDER):
            data = payload[
                (cylinder * 10 + sector) * 256 : (cylinder * 10 + sector + 1) * 256
            ]
            header = bytes([0, cylinder, sector])
            physical = bytes(8) + b"\xfd" + header + bytes([checksum(header)])
            physical += bytes(6) + b"\xfd"
            offsets[(cylinder, 0, sector)] = (
                len(prefix) + 6 + len(track_data) + 5 + len(physical)
            )
            physical += data
            if include_checksum:
                physical += bytes([checksum(data)])
            physical = physical.ljust(sector_size, b"\x00")
            track_data += (
                bytes([0x12, position, 0]) + struct.pack(">H", len(physical)) + physical
            )
    image = prefix + b"\x10\x80" + struct.pack(">I", len(track_data)) + track_data
    image += b"\x7e\x00\x00\x00\x00\x07" + b"UNKNOWN"
    return bytes(image), offsets
