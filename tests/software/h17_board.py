"""Heathkit H17 at the drive end of the USB connection.

Field layout and checksums: https://sebhc.github.io/sebhc/project8080/design_h17.html
The ordinary layout models the real 40-track capture in
https://github.com/keirf/greaseweazle/issues/582 (median sync offsets
0.750 and 2.124 ms). The optional alternative models the 4 µs halfcells
and byte gaps in https://github.com/mamedev/mame/blob/master/src/lib/formats/h17disk.cpp
"""

from bitarray import bitarray

from .drive_mechanics import SingleHeadMechanism
from .hard_sector_board import HardSectorBoard, checksum, sample_cells


def _field(payload):
    """A 0xfd sync, bytes and rotate-XOR check, all least significant bit first."""
    field = bitarray(endian="little")
    field.frombytes(b"\xfd" + payload + bytes([checksum(payload)]))
    return field


class H17Board(HardSectorBoard):
    """Use H8D order for payloads and header bytes, physical order for sector IDs.

    Setting data to None loads unrecorded, punched media. Deliberately allow
    inconsistent headers so the application has to handle them on capture.
    """

    def __init__(
        self,
        monkeypatch,
        pf,
        data,
        *,
        volumes=None,
        tracks=None,
        order=None,
        mame=False,
        **kwargs,
    ):
        super().__init__(monkeypatch, pf, data, **kwargs)
        assert pf.cylinders in (40, 80) and pf.heads in (1, 2)
        assert pf.bytes_per_sector == 256
        n = pf.total_sectors
        self.volumes = bytes(n) if volumes is None else volumes
        # Ultimeth DKH17 v3 p. 7 numbers tracks 0,2,... on side zero
        # and 1,3,... on side one. A supplied tracks array can override it.
        # https://heathkit.garlanger.com/software/library/Ultimeth/manuals/DKH17V3.pdf#page=7
        self.header_tracks = (
            bytes(i // 10 for i in range(n)) if tracks is None else tracks
        )
        self.order = bytes(range(10)) * (n // 10) if order is None else order
        assert len(self.volumes) == len(self.header_tracks) == len(self.order) == n
        self.mame = mame

    def _source_track(self, cylinder, head):
        c, half_track = divmod(cylinder, self.step)
        if (
            self.data is None
            or half_track
            or c >= self.pf.cylinders
            or head >= self.pf.heads
        ):
            return ()

        # Keep sector phase relative to the punched holes. HDOS media can
        # start with different IDs after the index on successive cylinders.
        size, lead, gap = (25_000, 15, 12) if self.mame else (25_600, 12, 17)
        data = bitarray(size, endian="little")
        data.setall(0)
        start = (c * self.pf.heads + head) * 10
        for i, sector in enumerate(self.order[start : start + 10]):
            lba = start + sector
            address = bytes([self.volumes[lba], self.header_tracks[lba], sector])
            payload = self.data[256 * lba : 256 * (lba + 1)]
            edge = round(self.holes[i] * size / self.ticks)
            if self.mame:
                # MAME pads the previous record with whole FM bytes. The
                # nominal 312.5-byte slots alternate 313 and 312 bytes.
                edge = (edge + 7) // 8 * 8
            header = edge + 8 * lead
            body = header + 8 * (5 + gap)
            data[header : header + 40] = _field(address)
            data[body : body + 2064] = _field(payload)
        cells = bitarray(2 * size, endian="little")
        cells[::2] = True
        cells[1::2] = data
        return self._transitions(cells)

    def _inspect(self, transitions):
        """Inspect clock, both sync positions and both checks from persisted flux."""
        cells = sample_cells(transitions, self.ticks, (51_200, 50_000))
        assert cells[::2].all(), "Broken H17 FM clock"
        data = cells[1::2]
        # sample_cells produces a big-endian bitarray. Look for the actual
        # wire sequence, reversing each byte only after finding the sync.
        sync = bitarray("10111111")
        assert len(self.holes) == 11 and self.holes[0] == 0
        edges = [round(t * len(data) / self.ticks) for t in self.holes[:10]]
        headers = []
        sectors = {}
        for start, end in zip(edges, edges[1:] + [len(data)]):
            slot = data[start:end]
            header = slot.find(sync)
            body = slot.find(sync, header + 40)
            # Distinct windows for Heath and MAME. Allow one data bit of
            # rounding when a hole falls between cells.
            header_us, body_us = 750, 2125
            if len(cells) == 50_000:
                padding_us = -start % 8 * 8
                header_us, body_us = 960 + padding_us, 2048 + padding_us
            assert abs(header * 200_000 / len(data) - header_us) <= 8, (
                "Misplaced H17 header sync"
            )
            assert abs(body * 200_000 / len(data) - body_us) <= 8, (
                "Misplaced H17 data sync"
            )
            assert body + 2064 <= len(slot), "H17 record crosses the next sector hole"
            addr = slot[header + 8 : header + 40]
            addr.bytereverse()
            address = addr.tobytes()
            assert checksum(address[:3]) == address[3], "Bad H17 header checksum"
            sector = address[2]
            assert sector < 10 and sector not in sectors, "Invalid H17 sector ID"
            headers.append(address[:3])
            field = slot[body + 8 : body + 2064]
            field.bytereverse()
            payload = field.tobytes()
            assert checksum(payload[:-1]) == payload[-1], "Bad H17 data checksum"
            sectors[sector] = payload[:-1]
        return tuple(headers), b"".join(sectors[i] for i in range(10))

    def _check_recording(self, transitions):
        return self._inspect(transitions)[1]

    def recorded_headers(self, cylinder, head):
        """Read (volume, track, sector) triples in physical slot order."""
        return self._inspect(self.tracks[cylinder, head])[0]


class SiemensBoard(SingleHeadMechanism, H17Board):
    """FDD100-5, 40-track, single-sided option with HS (load on select).

    Operations and Maintenance Manual §§4.1.11–4.2, pp. 4-4–4-5.
    https://deramp.com/downloads/floppy_drives/siemens/Siemens%20FDD100-5%20Operation%20Maintenance.pdf#page=41
    """

    model = "Siemens FDD100-5"
    track_count = 40
    step_ms = 25
    load_ms = 50
    access_ms = 40  # 25 ms travel followed by 15 ms settling.
