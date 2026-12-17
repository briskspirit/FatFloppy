"""In-memory USB drive with independently generated IBM tracks."""

from collections import Counter
from copy import deepcopy

from greaseweazle.flux import Flux

from fatfloppy.core.drivers import greaseweazle as gw


class MemoryDrive:
    sample_freq = 72_000_000

    def __init__(self, monkeypatch, pf, data=b""):
        self.pf = pf
        self.data = data
        self.position = (0, 0)
        self.flux = {}
        self.reads = Counter()
        self.writes = Counter()
        monkeypatch.setattr(gw.util, "usb_open", lambda _device: self)
        monkeypatch.setattr(
            gw.util, "with_drive_selected", lambda fn, *_args, **_kwargs: fn()
        )
        # Greaseweazle retains the most recent scan guess across disks.
        monkeypatch.setattr(gw.ibm.IBMTrack_Scan, "BEST_GUESS", None)

    def seek(self, cylinder, head):
        self.position = (cylinder, head)

    def make_track(self, cylinder, head):
        tf = self.pf.get_track_format(cylinder, head)
        definition = gw.ibm.IBMTrack_FixedDef("ibm." + tf.encoding.lower())
        definition.add_param("secs", str(tf.sectors_per_track))
        definition.add_param("bps", str(tf.bytes_per_sector))
        definition.add_param("rpm", str(self.pf.rpm))
        definition.add_param("rate", str(tf.rate))
        definition.add_param("id", str(tf.id_start))
        definition.add_param("interleave", str(tf.interleave))
        definition.finalise()
        track = definition.mk_track(cylinder, head)
        base = (cylinder * self.pf.heads + head) * tf.sectors_per_track
        for s in track.sectors:
            offset = (base + s.idam.r - tf.id_start) * tf.bytes_per_sector
            s.dam.data = (
                self.data[offset : offset + tf.bytes_per_sector]
                if self.data
                else bytes([s.idam.r]) * tf.bytes_per_sector
            )
            s.crc = s.idam.crc = s.dam.crc = 0
        return track

    def install(self, track):
        flux = track.master_track().flux()
        scale = self.sample_freq / flux.sample_freq
        self.flux[track.cyl, track.head] = Flux(
            [x * scale for x in flux.index_list],
            [x * scale for x in flux.list],
            self.sample_freq,
        )

    def read_track(self, *_args, **_kwargs):
        self.reads[self.position] += 1
        if self.position not in self.flux:
            self.install(self.make_track(*self.position))
        return deepcopy(self.flux[self.position])

    def write_track(self, *, flux_list, cue_at_index, terminate_at_index):
        assert cue_at_index and terminate_at_index
        self.writes[self.position] += 1
        self.flux[self.position] = Flux(
            [self.sample_freq * 60 / self.pf.rpm], flux_list, self.sample_freq
        )
