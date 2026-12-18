"""Inspect the simulated medium independently of Greaseweazle's IBM codec and PLL.

The board retains a revolution of flux between index pulses. Its ideal spindle
lets us quantise each transition directly using the nominal rate. Captures
from a physical drive would require clock recovery.
"""

from binascii import crc_hqx

from bitarray import bitarray
from bitarray.util import hex2ba


def _channel_bits(board, position, tf):
    assert board.writes[position] == 1, position
    index, ring = board.tracks[position]
    assert ring.endswith(index)
    # At 24 MHz every legal interval in these recordings fits in one USB
    # byte. The first interval spans index and includes the tail of the gap.
    intervals = ring[: -len(index)]
    assert 0 < min(intervals) <= max(intervals) < 250
    assert sum(intervals) == board.ticks
    nominal = 2 * tf.rate * 1000 * 60 / board.pf.rpm
    legal = (1, 2) if tf.encoding == "FM" else (2, 3, 4)
    codes = {}
    for interval in set(intervals):
        cells = interval * nominal / board.ticks
        assert abs(cells - round(cells)) < 0.15
        assert round(cells) in legal
        codes[interval] = bitarray("0" * (round(cells) - 1) + "1")
    bits = bitarray()
    bits.encode(codes, intervals)
    assert abs(len(bits) / nominal - 1) < 0.01
    return bits


def _field(bits, start, size, mark, mfm):
    """Check clocks and CRC, including the three A1 bytes only in MFM."""
    index = mark == 0xFC
    length = 1 if index else 1 + size + 2
    raw = bits[start : start + length * 16]
    assert len(raw) == length * 16
    data = raw[1::2]
    clocks = raw[::2]
    if mfm:
        previous = bitarray("0" if index else "1") + data[:-1]
        assert clocks == ~(previous | data), f"Invalid MFM clock at {start}"
    else:
        assert clocks[:8].tobytes() == (b"\xd7" if index else b"\xc7")
        assert clocks[8:].all(), f"Invalid FM clock at {start}"
    field = data.tobytes()
    assert field[0] == mark, (start, field[0], mark)
    if not index:
        prefix = b"\xa1" * 3 if mfm else b""
        assert crc_hqx(prefix + field, 0xFFFF) == 0, f"Bad CRC at {start}"
    return field[1 : 1 + size]


def _sector_order(tf, cylinder, head):
    """BIOS translation leaves IDs sequential. Hardware interleave spaces them."""
    step = 1 if tf.software_interleave else tf.interleave
    count = tf.sectors_per_track
    slot = (cylinder * (tf.cskew or 0) + head * (tf.hskew or 0)) % count
    slots = {}
    for sector_id in range(tf.id_start, tf.id_start + count):
        while slot in slots:
            slot = (slot + 1) % count
        slots[slot] = sector_id
        slot = (slot + step) % count
    return [slots[i] for i in range(count)]


def verify_written_track(board, cylinder, head, *, deleted_ids=()):
    """Verify physical CHRN and marks, returning payloads in sector-ID order."""
    tf = board.pf.get_track_format(cylinder, head)
    assert tf.encoding in ("MFM", "FM")
    bits = _channel_bits(board, (cylinder, head), tf)
    mfm = tf.encoding == "MFM"
    if mfm:
        # Three C2 or A1 sync bytes with missing clock transitions.
        indexes = [i + 48 for i in bits.search(hex2ba("5224" * 3))]
        fields = [i + 48 for i in bits.search(hex2ba("4489" * 3))]
    else:
        # One zero byte followed by an FM mark with missing clocks.
        indexes = [i + 16 for i in bits.search(hex2ba("aaaaf77a"))]
        fields = sorted(
            i + 16
            for mark in ("f57e", "f56f", "f56a")
            for i in bits.search(hex2ba("aaaa" + mark))
        )
    assert len(fields) == tf.sectors_per_track * 2
    assert len(indexes) == int(tf.iam_present)
    if indexes:
        assert indexes[0] < fields[0]
        _field(bits, indexes[0], 0, 0xFC, mfm)
    size = tf.bytes_per_sector
    payloads = {}
    for i, sector_id in enumerate(_sector_order(tf, cylinder, head)):
        address = _field(bits, fields[2 * i], 4, 0xFE, mfm)
        assert tuple(address) == (cylinder, head, sector_id, size.bit_length() - 8)
        mark = 0xF8 if sector_id in deleted_ids else 0xFB
        payloads[sector_id] = _field(bits, fields[2 * i + 1], size, mark, mfm)
    assert set(deleted_ids) <= payloads.keys()
    return b"".join(payloads[i] for i in sorted(payloads))
