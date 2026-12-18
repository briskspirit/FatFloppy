"""Independent Altair 88-DCDD and 88-MDS magnetic media.

The sensor sees 32 or 16 sector holes plus index. After the controller's
read-clear window, the first one is bit 7 of the first byte. There is no
distinct sync byte. Frames here are in physical slot order. Any software
interleave, checksums or sector numbering are part of the disk contents.

88-DCDD, disk programming and controller theory:
https://deramp.com/downloads/altair/hardware/8_inch_floppy/Altair%20Floppy%20(88-DCDD)%20Manual.pdf
New Write Delay (NWD), original clear 280 µs vs. updated 389 µs, p. 2:
https://deramp.com/downloads/altair/hardware/8_inch_floppy/New%20Controller%20Timing%20(1978)/Notice%20from%20MITS.pdf
88-MDS, printed pp. 70, 89–91, 96–99, 111. The programming appendix
calls this MFM, but the circuit has an unconditional 8 µs clock with
a pulse in the middle of the bit only for ones (FM).
https://deramp.com/downloads/altair/hardware/foley_8800b_computer/8800bdm-sm.pdf
"""

from bitarray import bitarray

from .drive_mechanics import SingleHeadMechanism
from .hard_sector_board import HardSectorBoard, sample_cells

_FRAME = 137


class MITSBoard(HardSectorBoard):
    """Virtual Greaseweazle with raw 137-byte records or a punched blank.

    legacy starts the data earlier, modeling the pre-NWD timing on 8-inch
    disks and an earlier data strobe within tolerance on the Mini Disk.
    tg43 simulates an adapter using pin 2 for active-low write current
    selection on the inner tracks of an 8-inch drive.
    """

    def __init__(self, monkeypatch, pf, data, *, legacy=False, tg43=False, **kwargs):
        # The browser geometry counts the 128 user bytes only. The drive
        # never sees those in isolation, so load the full frames here.
        super().__init__(monkeypatch, pf, None, **kwargs)
        assert (pf.cylinders, self.sectors, pf.rpm) in ((77, 32, 360), (35, 16, 300))
        assert pf.heads == 1 and pf.bytes_per_sector == 128
        self.mini = self.sectors == 16
        assert self.mini or self.step == 1
        assert not (self.mini and tg43)
        self.tg43 = tg43
        self.pin2_at_write = []
        self.legacy = legacy
        self.track_bytes = self.sectors * _FRAME
        size = self.track_bytes * pf.cylinders
        if data is not None:
            # SIMH-style trailing padding has no physical position.
            assert len(data) in (size, (size + 127) // 128 * 128)
            self.data = data[:size]
        # A vintage controller has a fixed write clock. Use the nearest
        # whole number of bits per revolution, as distinct from rounding
        # the period of every slot independently.
        self.bits_per_turn = round((125_000 if self.mini else 250_000) * 60 / pf.rpm)
        self.lead = 18 if self.mini else 14

    def _source_track(self, cylinder, head):
        c, half = divmod(cylinder, self.step)
        if self.data is None or half or head or c >= self.pf.cylinders:
            return ()
        # Model the write-clear interval and the controller's subsequent
        # byte request, software response and shift register load.
        lead = self.lead
        if self.legacy:
            lead = 17 if self.mini else 11
        cells = bitarray(2 * self.bits_per_turn)
        cells[::2] = True
        cells[1::2] = False
        start = c * self.track_bytes
        for slot in range(self.sectors):
            # A simulated missing pulse should not erase magnetic data.
            if len(self.holes) == self.sectors + 1:
                edge = round(self.holes[slot] * self.bits_per_turn / self.ticks)
            else:
                edge = round(slot * self.bits_per_turn / self.sectors)
            offset = start + slot * _FRAME
            record = bitarray(endian="big")
            record.frombytes(self.data[offset : offset + _FRAME])
            first = 2 * (edge + 8 * lead) + 1
            cells[first : first + 2 * len(record) : 2] = record
        return self._transitions(cells)

    def _check_write_request(self, data):
        super()._check_write_request(data)
        self.pin2_at_write.append((self.cylinder, self.pin2))
        if self.tg43:
            assert self.pin2 == (self.cylinder < 43), (
                "Incorrect active-low TG43 at write"
            )

    def _check_recording(self, transitions):
        # Accept the near-nominal analog medium and an integer-bit-per-slot
        # mastering clock. Decode exclusively from persisted transitions.
        slot_bits = int(self.bits_per_turn / self.sectors + 0.5)
        cells = sample_cells(
            transitions,
            self.ticks,
            (2 * self.bits_per_turn, 2 * slot_bits * self.sectors),
        )
        assert cells[::2].all(), "Missing MITS FM clock"
        data = cells[1::2]
        assert len(self.holes) == self.sectors + 1 and self.holes[0] == 0
        edges = [round(t * len(data) / self.ticks) for t in self.holes[:-1]]
        result = bytearray()
        for lo, hi in zip(edges, edges[1:] + [len(data)]):
            slot = data[lo:hi]
            sync = slot.find(1)
            # Confirm the controller could have acquired sync at this
            # angle. The short pair in the last slot is NOT a data boundary.
            leads = [self.lead]
            if self.legacy:
                leads.append(17 if self.mini else 11)
            assert any(abs(sync - 8 * n) <= 1 for n in leads), "Misplaced MITS D7 sync"
            end = sync + 8 * _FRAME
            assert end <= len(slot), "MITS frame crosses sector hole"
            # The DSK ends at byte 137. MITS 248067A, p. 138 requires a
            # final zero byte on the medium before the rest of the gap.
            assert end + 8 <= len(slot) and not slot[end : end + 8].any(), (
                "MITS byte 138 must be present and zero"
            )
            result.extend(slot[sync:end].tobytes())
        return bytes(result)


class MiniDiskBoard(SingleHeadMechanism, MITSBoard):
    # 88-MDDR, controller TP-4 enforces 45 ms between steps. The drive
    # needs 50 ms for track-to-track access. See pp. 70, 90 and 112.
    model = "88-MDDR"
    track_count = 35
    sector_bytes = 128
    step_ms = 45
    access_ms = 50
    load_ms = 50


class FD400Board(SingleHeadMechanism, MITSBoard):
    # FD400 table 1-1. A 10 ms adjacent seek precedes 20 ms settling.
    # https://deramp.com/downloads/floppy_drives/pertec/FD400,%20FD5xx%20Drive%20Manual.pdf#page=17
    model = "Pertec FD400"
    track_count = 77
    sector_bytes = 128
    step_ms = 10
    access_ms = 30
    load_ms = 40

    def __init__(self, *args, cold=False, **kwargs):
        # The AC spindle can already be running. A cold-start test assumes
        # the maximum specified startup time after the motor request.
        self.spin_ms = 5000 if cold else 0
        super().__init__(*args, **kwargs)
