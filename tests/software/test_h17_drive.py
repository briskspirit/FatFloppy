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
        bytes(i // 10 for i in range(n)),
    )
    board = H17Board(
        monkeypatch,
        pf,
        None if blank else capture.data,
        volumes=capture.volumes,
        order=capture.order,
        tracks=capture.tracks,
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
    assert d.physical_format.track_formats[0].rate == 128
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


def test_overwrite_requires_confirmation_separate_drive_and_correct_firmware(
    monkeypatch,
):
    d, b, image = _drive(monkeypatch)
    with pytest.raises(PermissionError):
        d.write_h17_disk(image, confirm_overwrite=True)
    d.read_only = False
    with pytest.raises(PermissionError):
        d.write_h17_disk(image)
    with pytest.raises(ValueError):
        d.write_h17_disk(image.data, confirm_overwrite=True)
    b.firmware = (1, 5)
    with pytest.raises(PermissionError, match="firmware 1.6"):
        d.write_h17_disk(image, confirm_overwrite=True)
    assert b.closed and not b.motor_starts
    d.initialize()
    assert d.image_data == image.data
    with pytest.raises(ValueError, match="separate"):
        d.write_h17_disk(image, confirm_overwrite=True)
    assert not b.writes
    d.close()


def test_write_nonuniform_punched_blank_and_read_back(monkeypatch):
    d, b, image = _drive(monkeypatch, blank=True, rpm=297)
    d.read_only = False
    d.verify_writes = False
    # Nonuniform sector spacing. The record starts must follow the holes.
    b.holes = tuple(
        t + (b.ticks // 800 if i in (1, 3, 4, 6, 7) else 0)
        for i, t in enumerate(b.holes)
    )
    d.write_h17_disk(image, confirm_overwrite=True)
    assert b.closed and not b.motor and not b.selected
    assert b.hard_sector_ticks == [int(b.ticks / 10)] * 40
    assert list(b.writes) == [(i, 0) for i in reversed(range(40))]
    assert sum(b.reads.values()) == 1 + 3 * 40
    assert b"".join(b.recorded_track(c, 0) for c in range(40)) == image.data
    for c in range(40):
        assert b.recorded_headers(c, 0) == tuple(
            bytes([image.volumes[c * 10 + s], c, s])
            for s in image.order[c * 10 : c * 10 + 10]
        )
    d.initialize()
    assert H17Recording.from_driver(d) == image
    d.close()


@pytest.mark.parametrize("failure", ["soft", "rpm", "slip", "protected"])
def test_bad_destination_or_unstable_speed(monkeypatch, failure):
    d, b, image = _drive(monkeypatch, blank=True, rpm=360 if failure == "rpm" else 300)
    d.read_only = False
    if failure == "soft":
        b.holes = (0,)
    elif failure == "slip":
        b.passive_writes = True
        b.before_write = lambda *_: b.set_rpm(298.35)
    elif failure == "protected":
        b.write_protected = True
    with pytest.raises(
        OSError, match="sync timing" if failure == "slip" else "write did not complete"
    ):
        d.write_h17_disk(image, confirm_overwrite=True)
    assert b.closed and len(b.writes) == (1 if failure == "slip" else 0)


@pytest.mark.parametrize(
    "failure", ["missed seek", "volume swap", "order swap", "after write"]
)
def test_header_only_changes_and_missed_seek_stop_edits(monkeypatch, failure):
    from pathlib import Path

    from fatfloppy.core.controller import DiskController
    from fatfloppy.core.drivers.h17 import H17ImageDriver

    path = Path(__file__).parents[1] / "resources/cpm_h17/cpm22_h17_disk_i.h17disk"
    image = H17Recording.from_driver(H17ImageDriver(str(path)))
    b = H17Board(monkeypatch, h17_geometry(image.format), image.data, order=image.order)
    c = DiskController()
    assert c.open_disk(
        "simulated",
        "PHYSICAL",
        drive_size="5.25",
        h17_format=image.format,
        allow_physical_writes=True,
    )
    d = c.driver
    assert not c.write_block_reason
    if failure == "volume swap":
        b.volumes = image.volumes[:-1] + b"\xff"
        b.tracks.clear()
    elif failure == "order swap":
        b.order = image.order[:-2] + image.order[-2:][::-1]
        b.tracks.clear()
    elif failure == "missed seek":
        # Lose one step on the way back from a successful full-disk
        # comparison. A neighboring cylinder must never be overwritten.
        seek = d.usb.seek

        def miss(cylinder, head):
            return seek(4 if cylinder == 3 and b.cylinder == 39 else cylinder, head)

        monkeypatch.setattr(d.usb, "seek", miss)
    else:

        def damage(cylinder, head):
            if b.writes:
                b.tracks[cylinder, head] = b.tracks[cylinder + 1, head]

        b.before_read = damage
    offset = 3 * 2560
    changed = (
        image.data[:offset] + bytes([image.data[offset] ^ 1]) + image.data[offset + 1 :]
    )
    with pytest.raises(OSError, match="Disk changed|Wrong H17 track"):
        d.apply_h17_image(changed)
    assert d.read_only and not d.image_data and not d.dirty
    with pytest.raises(PermissionError):
        d.apply_h17_image(changed)
    c.close_disk()
    assert sum(b.writes.values()) == (1 if failure == "after write" else 0)


def test_stop_capture_restores_settings_and_discards_headers(monkeypatch):
    driver, board, _ = _drive(monkeypatch)
    delays = board.delays
    with (
        report_drive_activity(lambda *_: None, lambda: len(board.reads) >= 2),
        pytest.raises(InterruptedError),
    ):
        driver.initialize()
    assert not driver.image_data and not driver.h17_order and not driver.initialized
    assert (
        board.delays == delays
        and board.closed
        and not board.selected
        and not board.motor
    )
    assert not board.writes


@pytest.mark.parametrize(
    "cell,reason",
    [
        (12 * 16 + 1, "sync"),
        (13 * 16 + 1, "header checksum"),
        (34 * 16 + 1, "sync"),
        (35 * 16 + 1, "data checksum"),
        (36 * 16, "FM clock"),
    ],
)
def test_corrupted_wire_field_is_retried_and_never_padded(monkeypatch, cell, reason):
    driver, board, _ = _drive(monkeypatch)
    # Toggle a single magnetic transition. The address bytes, payload,
    # checks and clocks are otherwise identical to the good recording.
    times = set(board._source_track(0, 0))
    times.symmetric_difference_update([round((cell + 1) * board.ticks / 51200)])
    board.tracks[0, 0] = sorted(times)
    with pytest.raises(OSError, match=reason):
        driver.initialize()
    assert board.reads == {(0, 0): 3}  # speed measurement, initial read, retry
    assert board.closed and not driver.image_data


@pytest.mark.parametrize("failure", ["header", "order", "late"])
def test_valid_checksum_cannot_hide_wrong_sector_or_slot(monkeypatch, failure):
    driver, board, image = _drive(monkeypatch, blank=True)
    driver.read_only = False
    board.data = image.data
    if failure == "order":
        board.order = image.order[:-2] + image.order[-2:][::-1]
    else:
        board.volumes = image.volumes[:-1] + b"\x01"

    def substitute(c, h):
        if c == 39 and len(board.writes) == (40 if failure == "late" else 1):
            # A different but internally valid recording with identical
            # H8D bytes. Only the header/slot comparison can detect this.
            board.tracks[c, h] = board._source_track(c, h)

    board.before_read = substitute
    with pytest.raises(OSError, match="verification failed"):
        driver.write_h17_disk(image, confirm_overwrite=True)
    assert len(board.writes) == (40 if failure == "late" else 1)
    assert board.closed and not board.motor
