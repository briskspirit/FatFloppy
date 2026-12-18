"""Optional real-flux replay. Set FATFLOPPY_H17_SCP to a directory with both
unpacked Siemens FDD100-5 captures from https://github.com/keirf/greaseweazle/issues/582.
"""

import os
from array import array
from itertools import accumulate
from pathlib import Path

import pytest
from greaseweazle.image.scp import SCP

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.h17_drive import decode_track
from fatfloppy.core.h17_recording import H17Recording, h17_geometry, h17_image_recording
from fatfloppy.core.hard_sectors import identify_hard_sectors

from ..software.h17_board import SiemensBoard

pytestmark = pytest.mark.skipif(
    not os.environ.get("FATFLOPPY_H17_SCP"), reason="External H17 flux captures"
)


@pytest.mark.parametrize("raw", [True, False])
def test_read_h17_scp(raw):
    path = Path(os.environ["FATFLOPPY_H17_SCP"]) / (
        "test_hard.scp" if raw else "test_hard_no_raw.scp"
    )
    scp = SCP.from_file(str(path), None, {})
    data = bytearray()
    orders = set()
    for cylinder in range(40):
        flux = scp.get_track(cylinder, 0)
        if raw:
            assert identify_hard_sectors(flux, False, "H17") == 300
        else:
            # This SCP has only grouped revolutions. Approximate slot
            # boundaries for offline replay only. Hardware requires all holes.
            flux.sector_list = [[ticks / 10] * 10 for ticks in flux.index_list]
        track = decode_track(flux, cylinder)
        assert track.volumes == bytes(10)
        orders.add(track.order)
        data.extend(track.data)
    assert len(orders) > 1
    assert (
        data
        == (Path(__file__).parents[1] / "resources/HDOS/HDOS_2-0_TEST.h8d").read_bytes()
    )


def test_real_flux_over_usb_through_save_as_and_restore(monkeypatch, tmp_path):
    """Replay a complete turn per cylinder, keeping all eleven measured edges."""
    source = Path(os.environ["FATFLOPPY_H17_SCP"]) / "test_hard.scp"
    scp = SCP.from_file(str(source), None, {})
    fmt = "h17.40.ss"
    board = SiemensBoard(monkeypatch, h17_geometry(fmt), None)
    positions = {}
    for c in range(40):
        flux = scp.get_track(c, 0)
        pulses = list(flux.index_list)
        identify_hard_sectors(flux, False, "H17")
        period = flux.index_list[0]
        # Locate the first complete turn, including both measured short
        # intervals. The same time conversion applies to flux and pulses.
        start = next(
            n for n in range(11) if pulses[n : n + 9] == flux.sector_list[0][:9]
        )
        assert sum(pulses[start : start + 11]) == period
        ratio = board.sample_freq / flux.sample_freq
        positions[c] = (
            round(period * ratio),
            (0, *(round(t * ratio) for t in accumulate(pulses[start : start + 10]))),
        )
        board.tracks[c, 0] = array(
            "I", (round(t * ratio) for t in accumulate(flux.list) if t <= period)
        )

    def index(c, _head):
        board.ticks, board.holes = positions[c]

    board.before_read = index
    settings = DriveSettings(50000, 25000, 15, 1000)
    options = {"drive_size": "5.25", "drive_settings": settings, "h17_format": fmt}
    c = DiskController()
    assert c.open_disk("simulated", "PHYSICAL", drive_letter="2", **options)
    original = H17Recording.from_driver(c.driver)
    assert (
        original.data
        == (Path(__file__).parents[1] / "resources/HDOS/HDOS_2-0_TEST.h8d").read_bytes()
    )
    assert c.filesystem.filesystem_type == "HDOS"
    files = c.list_directory_strict()
    assert len(files) == 61
    saved = tmp_path / "Siemens.h17disk"
    assert c.export_disk(str(saved), "H17")
    c.close_disk()
    assert board.closed and not board.writes
    assert c.open_disk(str(saved))
    target = SiemensBoard(monkeypatch, h17_geometry(fmt), None, rpm=297)
    driver = GreaseweazleDriver("simulated", drive="2", **options)
    driver.read_only = False
    driver.write_h17_disk(h17_image_recording(c), confirm_overwrite=True)
    assert len(target.writes) == 40
    driver.initialize()
    assert H17Recording.from_driver(driver) == original
    driver.close()
    c.close_disk()
