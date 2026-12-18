"""A simulated USB board, by default with an IBM soft-sector floppy.

Only the board and medium are virtual. The application's real driver uses
Greaseweazle's USB commands, drive selection, retry logic, PLL and codecs.
The board has ideal speed and timing. It models neither mechanical faults
nor the electrical interface. No device discovery or serial port is needed.
"""

import struct
from collections import Counter
from itertools import accumulate

from greaseweazle import usb
from serial.tools.list_ports_common import ListPortInfo

from fatfloppy.core import greaseweazle_transport as transport
from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.drivers.greaseweazle import ibm, util


def _index(delay):
    """An index event counts ticks since the last flux transition."""
    return bytes([255, usb.FluxOp.Index]) + bytes(
        (((delay >> shift) & 127) << 1) | 1 for shift in (0, 7, 14, 21)
    )


class SimulatedBoard:
    sample_freq = 24_000_000
    firmware = (1, 6)

    def __init__(self, monkeypatch, pf, data, *, drive="A", step=1, rpm=None):
        """Load sector-ID ordered bytes or None for spinning, unrecorded media."""
        assert data is None or len(data) == pf.total_bytes
        self.pf = pf
        self.data = data
        self.drive = util.Drive()(drive)
        self.step = step
        self.ticks = round(60 * self.sample_freq / (rpm or pf.rpm))
        self.before_read = self.before_write = None
        self.write_protected = False
        self.pin28_supported = True
        self.no_index = False
        # Select, step, seek settle, motor, watchdog, pre/post-write and
        # index mask. Truncate this tuple to emulate an older firmware.
        self.delays = (10, 3000, 15, 750, 5000, 1100, 1200, 180)
        self.delay_writes = []
        self.pin2 = True
        self.pin2_supported = True
        self.pin2_writes = []
        self.reads = Counter()
        self.writes = Counter()
        self.tracks = {}
        self.cylinder = self.head = 0
        self.motor = self.selected = False
        self.motor_starts = 0
        self.closed = True
        self._reply = bytearray()
        self._writing = False
        port = ListPortInfo("simulated")
        port.vid, port.pid, port.serial_number = 0x1209, 0x4D69, "GW-SIMULATED"
        monkeypatch.setattr(util, "comports", lambda: [port])
        monkeypatch.setattr(util, "find_port", lambda: "simulated")
        monkeypatch.setattr(transport, "DrivePort", self.port)
        monkeypatch.setattr(gw, "open_board", self.connect)
        # The scan codec remembers a timing guess across disks.
        monkeypatch.setattr(ibm.IBMTrack_Scan, "BEST_GUESS", None)

    def port(self, device, *, timeout, write_timeout):
        assert self.closed and 0 < timeout < 60 and 0 < write_timeout < 60
        self.device = device
        return self

    def connect(self, device):
        self._unit = transport.open_board(device)
        return self._unit

    def reset_output_buffer(self):
        self._writing = False

    def reset_input_buffer(self):
        self._reply.clear()

    def open(self):
        self.closed = False

    def close(self):
        self.closed = True

    @property
    def in_waiting(self):
        return len(self._reply)

    def read(self, size):
        assert not self.closed and size <= len(self._reply)
        data = bytes(self._reply[:size])
        del self._reply[:size]
        return data

    def write(self, data):
        assert not self.closed and not self._reply
        pos = (self.cylinder, self.head)
        if self._writing:
            self._writing = False
            intervals, _ = self._unit._decode_flux(data)
            # Terminate at the next index, dropping the write splice extension
            # and the USB end-of-stream dummy. Never retain a sector buffer.
            self.tracks[pos] = self._revolution(intervals)
            self.writes[pos] += 1
            self._reply.append(0)
            return len(data)

        command, size = data[:2]
        assert size == len(data)
        ack = usb.Ack.Okay
        reply = b""
        if command == usb.Cmd.GetInfo:
            assert data[2] == usb.GetInfo.Firmware
            reply = struct.pack("<4BI24x", *self.firmware, 1, 22, self.sample_freq)
        elif command in (usb.Cmd.GetParams, usb.Cmd.SetParams):
            assert data[2] == usb.Params.Delays
            layout = struct.Struct(f"<{len(self.delays)}H")
            length = data[3] if command == usb.Cmd.GetParams else size - 3
            if length != layout.size:
                # Delays probes successively shorter blocks on BadCommand.
                ack = usb.Ack.BadCommand
            elif command == usb.Cmd.GetParams:
                reply = layout.pack(*self.delays)
            else:
                self.delays = layout.unpack(data[3:])
                self.delay_writes.append(self.delays)
        elif command == usb.Cmd.SetBusType:
            assert data[2] == self.drive.bus.value
        elif command == usb.Cmd.Select:
            assert data[2] == self.drive.unit_id and not self.selected
            self.selected = True
        elif command == usb.Cmd.Motor:
            assert self.selected and data[2] == self.drive.unit_id
            self.motor = bool(data[3])
            if self.motor:
                self.motor_starts += 1
        elif command == usb.Cmd.Deselect:
            assert not self.motor
            self.selected = False
        elif command == usb.Cmd.Seek:
            assert self.motor and self.selected
            self.cylinder = data[2]
        elif command == usb.Cmd.GetPin and data[2] == 26:
            # Track zero is active low.
            reply = bytes([int(self.cylinder != 0)])
        elif command == usb.Cmd.GetPin and data[2] == 28 and self.pin28_supported:
            reply = bytes([not self.write_protected])
        elif command in (usb.Cmd.GetPin, usb.Cmd.SetPin):
            if data[2] != 2 or not self.pin2_supported:
                ack = usb.Ack.BadPin
            elif command == usb.Cmd.GetPin:
                reply = bytes([self.pin2])
            else:
                assert data[3] in (0, 1)
                self.pin2 = bool(data[3])
                self.pin2_writes.append(self.pin2)
        elif command == usb.Cmd.Head:
            self.head = data[2]
        elif command == usb.Cmd.ReadFlux and self.no_index:
            ack = usb.Ack.NoIndex
        elif command == usb.Cmd.ReadFlux:
            assert self.motor and self.selected
            ticks, indices = struct.unpack("<IH", data[2:])
            self.reads[pos] += 1
            if self.before_read:
                self.before_read(*pos)
            if pos not in self.tracks:
                self.tracks[pos] = self._source_track(*pos)
            reply = self._read_stream(self.tracks[pos], ticks, indices)
        elif command == usb.Cmd.WriteFlux:
            assert self.motor and self.selected
            self._check_write_request(data)
            if self.before_write:
                self.before_write(*pos)
            if self.write_protected:
                ack = usb.Ack.Wrprot
            else:
                self._writing = True
        elif command != usb.Cmd.GetFluxStatus:
            raise AssertionError(f"Unexpected board command {command}")
        self._reply.extend((command, ack))
        self._reply.extend(reply)
        return size

    def _read_stream(self, track, ticks, indices):
        assert indices >= 2 and self.ticks * indices <= ticks <= self.sample_freq * 3
        index, ring = track
        # The mechanical model gives no timing credit for the initial
        # partial turn. Only complete revolutions are guaranteed.
        self.capture_ticks = self.ticks * (indices - 1)
        # Unit.read_track() returns uncued flux. Include a partial turn
        # and then the requested number of full revolutions.
        return b"\x01" + index + ring * (indices - 1) + b"\x00"

    def _check_write_request(self, data):
        assert data[2:] == b"\x01\x01"  # start and stop at index

    def _source_track(self, cylinder, head):
        logical, half_track = divmod(cylinder, self.step)
        if (
            self.data is None
            or half_track
            or logical >= self.pf.cylinders
            or head >= self.pf.heads
        ):
            # No recorded sector headers, but the spindle still turns.
            return self._revolution([200] * (self.ticks // 200))
        tf = self.pf.get_track_format(logical, head)
        definition = ibm.IBMTrack_FixedDef("ibm." + tf.encoding.lower())
        for key, value in (
            ("bps", tf.bytes_per_sector),
            ("secs", tf.sectors_per_track),
            ("id", tf.id_start),
            ("interleave", tf.rotational_interleave),
            ("rate", tf.rate),
            ("rpm", self.pf.rpm),
            ("iam", "yes" if tf.iam_present else "no"),
        ):
            definition.add_param(key, str(value))
        definition.finalise()
        track = definition.mk_track(logical, head)
        offset = self.pf.chs_to_byte_offset(logical, head, 0)
        size = tf.sectors_per_track * tf.bytes_per_sector
        assert track.set_img_track(self.data[offset : offset + size]) == size
        flux = track.master_track().flux(revs=1)
        # A disk in a faster drive has the same bit count per turn.
        scale = self.ticks / flux.ticks_per_rev
        transitions = [round(t * scale) for t in accumulate(flux.list)]
        return self._revolution(
            [t - last for t, last in zip(transitions, [0] + transitions)]
        )

    def _revolution(self, intervals):
        # The read stream contains the gap across index exactly once.
        remaining = self.ticks
        ring = []
        for interval in intervals:
            if interval > remaining:
                break
            remaining -= interval
            ring.append(interval)
        assert ring and remaining < self.ticks // 100
        ring[0] += remaining
        # Greaseweazle appends a dummy interval and terminator to USB writes.
        # A read stream instead carries index markers between revolutions.
        dummy = self._unit._encode_flux([])
        stream = self._unit._encode_flux(ring)
        index = _index(remaining)
        return index, bytes(stream[: -len(dummy)]) + index
