"""H17 recording via the real Greaseweazle USB command layer."""

from dataclasses import replace

import pytest

from fatfloppy.core.drive_activity import report_drive_activity
from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.driver_factory import DriverFactory
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.h17_recording import H17Recording, h17_geometry

from .h17_board import H17Board


def _drive(monkeypatch, fmt="h17.40.ss", *, blank=False, step=1, **kwargs):
    pf = h17_geometry(fmt)
    n = pf.total_sectors
    capture = H17Recording(
        fmt,
        bytes(i % 251 for i in range(n * 256)),
        bytes(i % 256 for i in range(n)),
        bytes((i + 3 * (i // 10) + 5) % 10 for i in range(n)),
        bytes(i // (10 * pf.heads) for i in range(n)),
    )
    board = H17Board(
        monkeypatch,
        pf,
        None if blank else capture.data,
        volumes=capture.volumes,
        order=capture.order,
        drive="1",
        step=step,
        **kwargs,
    )
    driver = DriverFactory.create(
        "physical",
        "simulated",
        drive_size="5.25",
        drive_letter="1",
        double_step=step == 2,
        h17_format=fmt,
        drive_settings=DriveSettings(50000, 25000, 15, 1000, False),
    )
    return driver, board, capture


@pytest.mark.parametrize(
    "fmt,rpm,step,mame",
    [
        ("h17.40.ss", 297, 1, False),
        ("h17.40.ds", 360, 2, True),
        ("h17.80.ss", 303, 1, True),
        ("h17.80.ds", 300, 1, False),
    ],
)
def test_capture_snapshot(monkeypatch, fmt, rpm, step, mame):
    d, b, image = _drive(
        monkeypatch, fmt, step=step, rpm=rpm, mame=mame, first_sector=10
    )
    events = []
    original = b.delays
    with report_drive_activity(lambda *event: events.append(event)):
        d.initialize()
    assert H17Recording.from_driver(d) == image
    pf = b.pf
    assert (
        d.read_only
        and not d.allows_geometry_override
        and not d.supports_in_place_formatting
    )
    assert b.delays == original and b.pin2_writes == [False, True]
    assert set(b.reads) == {
        (c * step, h) for c in range(pf.cylinders) for h in range(pf.heads)
    }
    assert events[-1][1:] == (pf.total_sectors // 10,) * 2
    reads = b.reads.copy()
    assert (
        d.run_track_batch(lambda: d.read_sector(pf.cylinders - 1, pf.heads - 1, 9))
        == image.data[-256:]
    )
    assert d.describe_sector(0, 0, 0).sector_id == 0
    assert "slot 5" in d.describe_sector(0, 0, 0).detail
    assert reads == b.reads
    with pytest.raises(ValueError):
        d.set_physical_format(replace(pf, heads=3))
    d.read_only = False
    with pytest.raises(PermissionError):
        d.write_sector(0, 0, 0, bytes(256))
    with pytest.raises(PermissionError), d.formatting():
        pass
    d.close()


@pytest.mark.parametrize(
    "opts",
    [
        {"drive_size": "3.5"},
        {"drive_size": "5.25", "northstar_format": "northstar.fm.ss"},
        {"drive_size": "5.25", "double_step": True},
    ],
)
def test_format_guard(opts):
    with pytest.raises(ValueError):
        GreaseweazleDriver(h17_format="h17.80.ss", **opts)


@pytest.mark.parametrize("failure", ["duplicate", "track", "speed", "blank", "holes"])
def test_invalid_media_never_partially_mounted(monkeypatch, failure):
    d, b, image = _drive(
        monkeypatch, blank=failure == "blank", rpm=360 if failure == "speed" else 300
    )
    if failure == "duplicate":
        b.order = bytes(len(image.order))
    elif failure == "track":
        b.header_tracks = b"\x03" + image.tracks[1:]
    elif failure == "holes":
        b.holes = b.holes[:-1]
    with pytest.raises(OSError):
        d.initialize()
    assert not d.initialized and d.usb is None and not d.image_data and not b.writes
