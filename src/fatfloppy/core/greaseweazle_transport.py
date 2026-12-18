"""Open a board without the command-line client's exits or unbounded reads."""

from typing import Optional

from greaseweazle import usb
from greaseweazle.tools import util
from serial import Serial

# A silence limit on each transfer, independent of how many tracks we read.
IO_TIMEOUT_SECONDS = 10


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


def open_board(device: Optional[str]) -> usb.Unit:
    """Perform the normal firmware handshake without switching firmware modes."""
    port = DrivePort(
        device or util.find_port(),
        timeout=IO_TIMEOUT_SECONDS,
        write_timeout=IO_TIMEOUT_SECONDS,
    )
    try:
        unit = usb.Unit(port)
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
