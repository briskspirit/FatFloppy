"""MITS 88-DCDD and 88-MDS single-density FM tracks in physical slot order."""

from .drive_settings import DriveSettings, temporary_drive_settings
from .hard_sectors import HardSectorDrive, UnreadableSectorError
from .mits_recording import FRAME_SIZE, MITSRecording, mits_geometry


class MITSDrive(HardSectorDrive):
    # Two complete revolutions, even from an arbitrary starting hole.
    # MITS has no separate address mark or controller checksum. Verify the
    # entire 137-byte record twice, including bytes outside the OS checksum.
    capture_turns = 3

    def __init__(self, board, recording, double_step, *, tg43=False):
        self.format = recording
        self.mini = recording == "mits.mini"
        self.name = "Altair Mini Disk" if self.mini else "Altair 8-inch"
        if tg43 and self.mini:
            raise ValueError("TG43 applies only to the 8-inch drive")
        self.tg43 = tg43
        if double_step and not self.mini:
            raise ValueError("An 8-inch Altair disk cannot be double stepped")
        super().__init__(board, mits_geometry(recording), double_step)
        self.track_bytes = FRAME_SIZE * self.sectors
        self.period = 60 / self.geometry.rpm
        self.cell = 4e-6 if self.mini else 2e-6
        # Write Clear is followed by a byte request and shift-register
        # latency. Target 448 us (8-inch, MITS New Write Delay) and
        # 1152 us (Mini). Older 8-inch records can start earlier.
        self.lead = (18 if self.mini else 14) * 16

    def _fits(self, data):
        return isinstance(data, MITSRecording) and data.format == self.format

    def _ch(self, logical):
        return logical, 0

    def _track_data(self, data, logical):
        start = logical * self.track_bytes
        return data.data[start : start + self.track_bytes]

    def _recording(self, tracks):
        return MITSRecording(self.format, b"".join(tracks))

    def _decode(self, logical, flux, verify_timing):
        from greaseweazle.track import PLLTrack

        if not flux.list:
            raise UnreadableSectorError(f"No recorded Altair flux on track {logical}")
        raw = PLLTrack(clock=self.cell, data=flux, time_per_rev=self.period)
        if len(raw.revolutions) < 2:
            raise UnreadableSectorError(
                f"Missing second Altair revolution on track {logical}"
            )
        result = None
        for index, turn in enumerate(raw.revolutions):
            data = self._decode_turn(
                logical, *raw.get_revolution(index), turn.hardsector_bits, verify_timing
            )
            if result is not None and result != data:
                slot = (
                    next(i for i, (a, b) in enumerate(zip(result, data)) if a != b)
                    // FRAME_SIZE
                )
                raise OSError(
                    f"Conflicting Altair revolutions on track {logical}, slot {slot}"
                )
            result = data
        return result

    def _decode_turn(self, logical, bits, times, widths, verify_timing):
        from bitarray import bitarray

        if not widths or len(widths) != self.sectors:
            raise OSError(f"Missing Altair sector timing on track {logical}")
        # FM clocks interleaved with data, most significant bit first. The
        # first one after Read Clear is D7 of the sync byte itself. Detect
        # one full zero byte ahead of D7 without assuming byte alignment.
        sync = bitarray("10" * 8 + "11")
        read_clear = 500e-6 if self.mini else 140e-6
        latest = 1.65e-3 if self.mini else 675e-6
        first = int(read_clear / self.cell) - 16
        start = 0
        data = bytearray()
        for slot, width in enumerate(widths):
            pos = bits.find(sync, start + first, start + width)
            offset = pos + 16
            delay = sum(times[start:offset]) if pos >= 0 else 0
            where = f"track {logical}, slot {slot}"
            if not read_clear <= delay <= latest:
                raise UnreadableSectorError(f"Missing Altair D7 sync on {where}")
            end = offset + FRAME_SIZE * 16
            if end > start + width or not bits[offset:end:2].all():
                raise UnreadableSectorError(f"Incomplete Altair FM record on {where}")
            if verify_timing:
                self._check_write(bits, start, offset, end, delay, where)
            data.extend(bits[offset + 1 : end : 2].tobytes())
            start += width
        return bytes(data)

    def _check_write(self, bits, start, offset, end, delay, where):
        # Conservative software margins around our own sync targets,
        # measured relative to the local hole at nominal spindle speed.
        tolerance = 200e-6 if self.mini else 100e-6
        if abs(delay - self.lead * self.cell) > tolerance:
            raise OSError(
                f"Altair sync timing failed on {where} ({delay * 1e6:.0f} µs)"
            )
        # An earlier data bit after Read Clear would falsely trigger the
        # hardware. Check the clock-only run and the 138th (zero) byte.
        first = start + int(100e-6 / self.cell)
        first += (offset - first) % 2
        for gap in (bits[first:offset], bits[end : end + 16]):
            if len(gap) < 16 or not gap[::2].all() or gap[1::2].any():
                raise OSError(f"Altair FM gap verification failed on {where}")

    def _write_track(self, logical, data, original):
        if not self.tg43:
            return super()._write_track(logical, data, original)
        # 88-DCDD HCS and GW's --gen-tg43 write policy. Use an active-low
        # pin 2 only for explicitly wired drives. Restore the user's level
        # before reading back or advancing to another track, even on error.
        with temporary_drive_settings(self.board, DriveSettings(pin2=logical < 43)):
            super()._write_track(logical, data, original)

    def _make_master(self, _cylinder, _head, data):
        from bitarray import bitarray
        from greaseweazle.track import MasterTrack

        if len(data) != self.track_bytes or any(
            not value & 128 for value in data[::FRAME_SIZE]
        ):
            raise ValueError("Expected complete 137-byte Altair frames with D7 sync")
        # Round to whole clock/data pairs. align_gaps() adjusts only the
        # zero trailer of each slot to follow measured sector positions.
        width = 2 * int(self.period / (2 * self.cell * self.sectors) + 0.5)
        cells = bitarray(width * self.sectors)
        cells[::2] = True
        cells[1::2] = False
        payload = bitarray()
        payload.frombytes(data)
        for slot in range(self.sectors):
            first = slot * width + self.lead
            begin = slot * FRAME_SIZE * 8
            cells[first + 1 : first + FRAME_SIZE * 16 : 2] = payload[
                begin : begin + FRAME_SIZE * 8
            ]
        master = MasterTrack(
            bits=cells, time_per_rev=self.period, hardsector_bits=[width] * self.sectors
        )
        return master, self.lead + (FRAME_SIZE + 3) * 16
