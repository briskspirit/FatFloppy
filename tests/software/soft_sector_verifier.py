"""Inspect the simulated medium independently of Greaseweazle's IBM codec and PLL.

The board retains a revolution of flux between index pulses. Its ideal spindle
lets us quantise each transition directly using the nominal rate. Captures
from a physical drive would require clock recovery.
"""

from binascii import crc_hqx

from bitarray import bitarray
from bitarray.util import hex2ba


def _channel_bits(board, position, rate):
    assert board.writes[position] == 1, position
    index, ring = board.tracks[position]
    assert ring.endswith(index)
    # At 24 MHz every legal interval in these recordings fits in one USB
    # byte. The first interval spans index and includes the tail of the gap.
    intervals = ring[: -len(index)]
    assert 0 < min(intervals) <= max(intervals) < 250
    assert sum(intervals) == board.ticks
    nominal = 2 * rate * 1000 * 60 / board.pf.rpm
    codes = {}
    for interval in set(intervals):
        cells = interval * nominal / board.ticks
        assert abs(cells - round(cells)) < 0.15
        assert 2 <= round(cells) <= 4
        codes[interval] = bitarray("0" * (round(cells) - 1) + "1")
    bits = bitarray()
    bits.encode(codes, intervals)
    assert abs(len(bits) / nominal - 1) < 0.01
    return bits


def _field(bits, start, size, mark):
    """Check the MFM clocks and the CRC over the sync bytes, mark and body."""
    index = mark == 0xFC
    length = 1 if index else 1 + size + 2
    raw = bits[start : start + length * 16]
    assert len(raw) == length * 16
    data = raw[1::2]
    previous = bitarray("0" if index else "1") + data[:-1]
    assert raw[::2] == ~(previous | data), f"Invalid MFM clock at {start}"
    field = data.tobytes()
    assert field[0] == mark, (start, field[0], mark)
    if not index:
        assert crc_hqx(b"\xa1" * 3 + field, 0xFFFF) == 0, f"Bad CRC at {start}"
    return field[1 : 1 + size]


def verify_written_track(board, cylinder, head):
    """Verify physical CHRN and marks, returning payloads in sector-ID order."""
    tf = board.pf.get_track_format(cylinder, head)
    assert tf.encoding == "MFM" and tf.iam_present and tf.interleave == 1
    bits = _channel_bits(board, (cylinder, head), tf.rate)
    # Three C2 or A1 sync bytes with deliberately missing clock transitions.
    indexes = [i + 48 for i in bits.search(hex2ba("5224" * 3))]
    fields = [i + 48 for i in bits.search(hex2ba("4489" * 3))]
    assert len(fields) == tf.sectors_per_track * 2
    assert len(indexes) == 1 and indexes[0] < fields[0]
    _field(bits, indexes[0], 0, 0xFC)
    size = tf.bytes_per_sector
    payloads = []
    for i in range(tf.sectors_per_track):
        sector_id = tf.id_start + i
        address = _field(bits, fields[2 * i], 4, 0xFE)
        assert tuple(address) == (cylinder, head, sector_id, size.bit_length() - 8)
        payloads.append(_field(bits, fields[2 * i + 1], size, 0xFB))
    return b"".join(payloads)
