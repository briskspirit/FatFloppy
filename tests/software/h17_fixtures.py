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
