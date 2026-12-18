"""Open a board without the command-line client's exits or unbounded reads."""

from time import sleep
from typing import NamedTuple, Optional

from greaseweazle import usb
from greaseweazle.tools import util
from serial import Serial

# A silence limit on each transfer, independent of how many tracks we read.
IO_TIMEOUT_SECONDS = 10


class BoardPort(NamedTuple):
    device: str
    serial_number: Optional[str]
    location: Optional[str]


def discover_board_port() -> BoardPort:
    """Only auto-select an unambiguous board, without opening a serial port."""
    ports = [
        BoardPort(p.device, p.serial_number, p.location)
        for p in util.comports()
        if p.device and util.score_port(p) > 0
    ]
    if not ports:
        raise OSError("No Greaseweazle found. Check the connection or enter the port.")
    if len(ports) != 1:
        raise OSError(
            "Multiple possible Greaseweazle ports. Enter the device port "
            "explicitly: " + ", ".join(sorted(p.device for p in ports))
        )
    return ports[0]


class DrivePort(Serial):
    """The pinned USB client assumes that read(n) returns exactly n bytes."""

    def read(self, size=1):
        data = super().read(size)
        if len(data) != size:
            # In particular, returning b"" from a timed-out flux read can
            # leave Unit._read_track looping forever on an old byte.
            raise TimeoutError(
                f"Greaseweazle on {self.port} stopped responding. "
                "Check the USB connection and reopen the drive."
            )
        return data


class DriveUnit(usb.Unit):
    """Bound index-counted reads even when the USB stream never goes quiet."""

    port_name: str
    _selected_head: Optional[int] = None
    _wait_for_read = False

    def seek(self, cyl: int, head: int) -> None:
        if self._selected_head != head:
            self._wait_for_read = True
        super().seek(cyl, head)
        self._selected_head = head

    def read_track(self, revs: int, ticks: int = 0, nr_retries: int = 5):
        # Firmware 1.6 delays only writes on CMD_HEAD. The JU-475-2
        # (§2.2.7) and FD-35HFN-22 (§8.3.7) also need time before
        # reading, even with no cylinder motion. Allow >100 µs without
        # relying on USB latency. Same-side retries need no extra wait.
        if self._wait_for_read:
            sleep(0.000150)
            self._wait_for_read = False
        if ticks or not revs:
            # Explicitly timed captures have their own completion rules.
            return super().read_track(revs, ticks, nr_retries)
        # Firmware's no-index check only covers the first pulse. Losing the
        # signal later can leave even a healthy USB connection streaming gaps.
        # Allow 250 ms/turn plus time for the first index and the firmware's
        # normal 2 s no-index error. This also bounds the client's PLL retries.
        deadline = self.sample_freq * max(10, revs + 2) // 4
        flux = super().read_track(revs, deadline, nr_retries)
        if len(flux.index_list) < revs + 1:
            raise TimeoutError(
                "Lost floppy index pulses during capture. Check the disk and drive."
            )
        return flux


def open_board(device: Optional[str]) -> DriveUnit:
    """Perform the normal firmware handshake without switching firmware modes."""
    device = device or discover_board_port().device
    port = DrivePort(
        device,
        timeout=IO_TIMEOUT_SECONDS,
        write_timeout=IO_TIMEOUT_SECONDS,
    )
    try:
        unit = DriveUnit(port)
        unit.port_name = device
        if unit.update_mode:
            raise OSError(
                "Greaseweazle is in firmware update mode. Restart it in normal mode."
            )
        if unit.update_needed:
            raise OSError(
                f"Unsupported Greaseweazle firmware {unit.major}.{unit.minor}. "
                "Update the board firmware before opening the drive."
            )
        return unit
    except Exception:
        port.close()
        raise


def drive_intervals(wflux, ticks_per_rev: float) -> list[int]:
    """Scale a GW write stream to the spindle without cumulative rounding drift."""
    factor = ticks_per_rev / wflux.ticks_to_index
    flux_list = []
    rem = 0.0
    for interval in wflux.list:
        adjusted = interval * factor + rem
        val = round(adjusted)
        rem = adjusted - val
        flux_list.append(val)
    return flux_list
