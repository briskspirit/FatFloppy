"""Heath H17 controller records on a ten-sector hard-sectored disk."""

from dataclasses import dataclass

from .drive_activity import drive_activity
from .h17_recording import H17Recording, h17_geometry
from .hard_sectors import HardSectorDrive

# 128 kbit/s FM at 300 RPM. Bitcells alternate clock and data.
# In the Siemens FDD100-5 capture (Greaseweazle issue 582) header and
# data FD occur about 750 and 2125 us after the sector hole, respectively.
_REV = 0.2
_SLOT = 320 * 16
_CLOCK = _REV / (10 * _SLOT)
_HEADER = 12
_DATA = 34
_REVERSE = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


@dataclass(frozen=True)
class H17Track:
    data: bytes
    volumes: bytes
    order: bytes
    tracks: bytes


class UnreadableSectorError(OSError):
    """An incomplete record may benefit from one fresh capture."""


def _read_field(slot, start, size, name):
    from .drivers.h17 import _data_checksum

    field = slot[start : start + (size + 2) * 16]
    if len(field) != (size + 2) * 16 or not field[::2].all():
        raise UnreadableSectorError(f"Incomplete H17 {name} or lost FM clock")
    data = field[1::2].tobytes().translate(_REVERSE)
    if data[0] != 0xFD or _data_checksum(data[1:-1]) != data[-1]:
        raise UnreadableSectorError(f"Bad H17 {name} checksum")
    return data[1:-1]


def _decode_turn(bits, times, widths, allowed_tracks, verify_timing):
    from bitarray import bitarray

    # A zero followed by FD, least significant bit first, with FM clocks.
    sync = bitarray("10" * 8 + "1110111111111111")
    if not widths or len(widths) != 10:
        raise OSError("Missing H17 sector hole timing")
    payloads = {}
    volumes = bytearray(10)
    number = None
    start = 0
    for i, width in enumerate(widths):
        slot = bits[start : start + width]
        header = slot.find(sync) + 16
        body = slot.find(sync, header + 5 * 16, header + 32 * 16) + 16
        if header < 16 or body < 16:
            raise UnreadableSectorError(f"Missing H17 sync in slot {i}")
        if verify_timing:
            # Conservative write acceptance windows in nominal spindle time.
            # Reading vintage media also accepts different PLL lock gaps.
            ht = sum(times[start : start + header])
            dt = sum(times[start : start + body])
            if not (
                0.00055 <= ht <= 0.00095
                and 0.00190 <= dt <= 0.00235
                and 0.00115 <= dt - ht <= 0.00160
            ):
                raise OSError(
                    f"H17 sync timing failed in slot {i} ({ht * 1e6:.0f}, {dt * 1e6:.0f} µs)"
                )
        volume, track, sector = _read_field(slot, header, 3, "header")
        if track not in allowed_tracks or (number is not None and number != track):
            raise OSError(f"Wrong H17 track number {track} in slot {i}")
        number = track
        if sector >= 10 or sector in payloads:
            raise OSError(f"Invalid or duplicate H17 sector ID {sector} in slot {i}")
        payloads[sector] = _read_field(slot, body, 256, f"sector {sector} data")
        volumes[sector] = volume
        start += width
    return H17Track(
        b"".join(payloads[i] for i in range(10)),
        bytes(volumes),
        bytes(payloads),
        bytes([number]) * 10,
    )


def decode_track(flux, cylinder, *, logical=None, verify_timing=False):
    """Require complete, consistent revolutions with both check characters."""
    from greaseweazle.track import PLLTrack

    if not flux.list:
        raise UnreadableSectorError("No recorded H17 flux")
    raw = PLLTrack(clock=_CLOCK, data=flux, time_per_rev=_REV)
    track = None
    for i, rev in enumerate(raw.revolutions):
        current = _decode_turn(
            *raw.get_revolution(i),
            rev.hardsector_bits,
            (cylinder, logical),
            verify_timing,
        )
        if track and current != track:
            raise OSError("Conflicting H17 revolutions")
        track = current
    if not track:
        raise UnreadableSectorError("Missing H17 revolution")
    return track


def _encode_field(data):
    from .drivers.h17 import _data_checksum

    return b"\xfd" + data + bytes([_data_checksum(data)])


class H17Drive(HardSectorDrive):
    name = "Heathkit H17"

    def __init__(self, board, recording, double_step):
        self.format = recording
        super().__init__(board, h17_geometry(recording), double_step)
        if double_step and self.geometry.cylinders != 40:
            raise ValueError("H17 double stepping requires a 40-track disk")

    def _ch(self, logical):
        return divmod(logical, self.geometry.heads)

    def _fits(self, data):
        return isinstance(data, H17Recording) and data.format == self.format

    def _track_data(self, data, logical):
        sectors = slice(logical * 10, logical * 10 + 10)
        return H17Track(
            data.data[logical * 2560 : (logical + 1) * 2560],
            data.volumes[sectors],
            data.order[sectors],
            data.tracks[sectors],
        )

    def _recording(self, tracks):
        return H17Recording(
            self.format,
            b"".join(t.data for t in tracks),
            b"".join(t.volumes for t in tracks),
            b"".join(t.order for t in tracks),
            b"".join(t.tracks for t in tracks),
        )

    def read_track(self, logical, *, verify_timing=False):
        cylinder, head = self._seek(logical)
        location = f"cylinder {cylinder}, head {head}"
        for attempt in range(2):
            flux = self._read_flux()
            try:
                return decode_track(
                    flux, cylinder, logical=logical, verify_timing=verify_timing
                )
            except OSError as error:
                if attempt or not isinstance(error, UnreadableSectorError):
                    raise OSError(f"{error} on {location}") from error
                drive_activity(f"Retrying {location}")

    def _make_master(self, _cylinder, _head, data):
        from bitarray import bitarray
        from greaseweazle.track import MasterTrack

        image = bytearray(_SLOT * 10 // 16)
        for i, sector in enumerate(data.order):
            start = i * _SLOT // 16
            address = bytes([data.volumes[sector], data.tracks[sector], sector])
            payload = data.data[sector * 256 : (sector + 1) * 256]
            image[start + _HEADER : start + _HEADER + 5] = _encode_field(address)
            image[start + _DATA : start + _DATA + 258] = _encode_field(payload)
        bits = bitarray()
        bits.frombytes(image.translate(_REVERSE))
        cells = bitarray(2 * len(bits))
        cells[::2] = True
        cells[1::2] = bits
        return MasterTrack(
            bits=cells, time_per_rev=_REV, hardsector_bits=[_SLOT] * 10
        ), (_DATA + 258 + 8) * 16
