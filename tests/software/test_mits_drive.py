"""Altair disk operations using the real Greaseweazle protocol on simulated drives."""

from dataclasses import replace
from pathlib import Path

import pytest

from fatfloppy.core.drive_activity import report_drive_activity
from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.driver_factory import DriverFactory
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.mits_recording import MITSRecording, mits_geometry

from .mits_board import MITSBoard

_RESOURCES = Path(__file__).parents[1] / "resources/mits"


def _drive(
    monkeypatch, fmt="mits.mini", *, blank=False, native=False, step=1, **options
):
    mini = fmt == "mits.mini"
    pf = mits_geometry(fmt)
    name = (
        "lifeboat_cpm22_8inch.dsk"
        if not mini
        else "synthetic_altair_mini.dsk"
        if native
        else "cpm22at11_mini_5inch.dsk"
    )
    data = (_RESOURCES / name).read_bytes()[: pf.total_sectors * 137]
    recording = MITSRecording(fmt, data)
    board = MITSBoard(
        monkeypatch, pf, None if blank else data, drive="1", step=step, **options
    )
    driver = DriverFactory.create(
        "physical",
        "simulated",
        drive_size="5.25" if mini else "8",
        drive_letter="1",
        mits_format=fmt,
        double_step=step == 2,
        drive_settings=DriveSettings(50000, 45000, 5, 1000)
        if mini
        else DriveSettings(50000, 10000, 20, 5000),
    )
    return driver, board, recording


@pytest.mark.parametrize(
    "fmt,rpm,step,native",
    [
        ("mits.mini", 297, 1, True),
        ("mits.mini", 360, 2, False),
        ("mits.8", 357, 1, False),
    ],
)
def test_legacy_capture_preserves_physical_slots_and_logical_payloads(
    monkeypatch, fmt, rpm, step, native
):
    d, b, recording = _drive(
        monkeypatch, fmt, step=step, rpm=rpm, native=native, legacy=True, first_sector=0
    )
    events = []
    initial = b.delays
    with report_drive_activity(lambda *event: events.append(event)):
        d.initialize()
    count = b.pf.cylinders
    assert events[-1][1:] == (count, count)
    assert abs(d.spindle_rpm - rpm) < 0.1
    assert (
        d.read_only
        and not d.allows_geometry_override
        and not d.supports_in_place_formatting
    )
    assert MITSRecording.from_driver(d) == recording
    assert d.native_framing == native
    assert set(b.reads) == {(c * step, 0) for c in range(count)}
    reads = b.reads.copy()
    view = recording.view()
    for lba in range(b.pf.total_sectors):
        cyl, head, sector = b.pf.sector_chs(lba)
        assert d.read_frame(cyl, sector) == recording.data[lba * 137 : (lba + 1) * 137]
        assert d.describe_sector(cyl, head, sector) == view.describe_sector(
            cyl, head, sector
        )
        assert d.read_sector(cyl, head, sector) == view.read_sector(cyl, head, sector)
    assert b.reads == reads and b.delays == initial and not b.motor
    d.read_only = False
    with pytest.raises(PermissionError):
        d.write_sector(0, 0, 0, bytes(128))
    with pytest.raises(PermissionError), d.formatting():
        pass
    with pytest.raises(ValueError):
        d.set_physical_format(replace(d.physical_format, heads=2))
    d.close()


@pytest.mark.parametrize(
    "opts",
    [
        {"mits_format": "mits.8", "drive_size": "5.25"},
        {"mits_format": "mits.mini", "drive_size": "8"},
        {"mits_format": "mits.mini", "drive_size": "5.25", "h17_format": "h17.40.ss"},
        {"mits_format": "mits.8", "drive_size": "8", "double_step": True},
        {
            "mits_format": "mits.mini",
            "drive_size": "5.25",
            "drive_settings": DriveSettings(tg43=True),
        },
        {"drive_size": "8", "drive_settings": DriveSettings(tg43=True)},
    ],
)
def test_no_ambiguous_target(opts):
    with pytest.raises(ValueError):
        GreaseweazleDriver(**opts)


@pytest.mark.parametrize("failure", ["rpm", "index", "sector", "blank", "cancel"])
def test_reject_invalid_capture(monkeypatch, failure):
    d, b, _ = _drive(
        monkeypatch, rpm=360 if failure == "rpm" else 300, blank=failure == "blank"
    )
    if failure == "index":
        b.holes = b.holes[:-1]
    elif failure == "sector":
        b.holes = b.holes[:4] + b.holes[5:]
    with (
        report_drive_activity(
            lambda *_: None, lambda: failure == "cancel" and len(b.reads) > 1
        ),
        pytest.raises(InterruptedError if failure == "cancel" else OSError),
    ):
        d.initialize()
    assert not d.image_data and not d.initialized and not d.mits_view
    assert b.closed and not b.writes and not b.motor


@pytest.mark.parametrize("fmt,rpm", [("mits.8", 363), ("mits.mini", 303)])
def test_whole_disk_restore_tracks_match_with_independent_decoder(
    monkeypatch, fmt, rpm
):
    full = fmt == "mits.8"
    d, b, image = _drive(
        monkeypatch,
        fmt,
        rpm=rpm,
        blank=True,
        tg43=full,
        first_sector=32 if full else 16,
    )
    d.drive_settings = replace(d.drive_settings, tg43=full)
    d.read_only = False
    d.verify_writes = False
    n = b.pf.cylinders
    before = b.delays
    # Shift a subset of sector edges by about 2 percent of a sector.
    # A write with equal slots would put subsequent sync bits out of phase.
    b.holes = tuple(
        t + (round(b.ticks / b.sectors * 0.02) if i % 4 == 1 else 0)
        for i, t in enumerate(b.holes)
    )
    d.write_mits_disk(image, confirm_overwrite=True)
    assert b.closed and not b.motor and not b.selected and b.delays == before
    assert list(b.writes) == [(i, 0) for i in reversed(range(n))]
    assert b.hard_sector_ticks == [int(b.ticks / b.sectors)] * n
    assert sum(b.reads.values()) == 1 + 3 * n
    if full:
        assert b.pin2_at_write == [(i, i < 43) for i in reversed(range(n))]
        assert b.pin2
    else:
        assert not b.pin2_writes
    assert b"".join(b.recorded_track(i, 0) for i in range(n)) == image.data
    b.set_rpm(357 if full else 297)
    d.initialize()
    assert MITSRecording.from_driver(d) == image
    with pytest.raises(ValueError, match="separate"):
        d.write_mits_disk(image, confirm_overwrite=True)
    d.close()


def test_overwrite_requires_confirmation_framing_and_firmware(monkeypatch):
    d, b, image = _drive(monkeypatch)
    with pytest.raises(PermissionError):
        d.write_mits_disk(image, confirm_overwrite=True)
    d.read_only = False
    with pytest.raises(PermissionError):
        d.write_mits_disk(image)
    with pytest.raises(ValueError):
        d.write_mits_disk(bytes(b.pf.total_bytes), confirm_overwrite=True)
    with pytest.raises(ValueError):
        d.write_mits_disk(
            replace(image, data=bytes(1) + image.data[1:]), confirm_overwrite=True
        )
    b.firmware = (1, 5)
    with pytest.raises(PermissionError, match="firmware 1.6"):
        d.write_mits_disk(image, confirm_overwrite=True)
    assert b.closed and not b.motor_starts and not b.writes


@pytest.mark.parametrize(
    "fault", ["protect", "pin", "speed", "index", "step", "lost", "slip"]
)
def test_wrong_or_unstable_media_aborts_write(monkeypatch, fault):
    full = fault in ("protect", "pin", "speed")
    fmt = "mits.8" if full else "mits.mini"
    d, b, image = _drive(
        monkeypatch,
        fmt,
        blank=True,
        step=2 if fault == "step" else 1,
        rpm=300 if fault == "speed" else None,
    )
    d.read_only = False
    d.drive_settings = replace(d.drive_settings, tg43=full)
    b.write_protected = fault == "protect"
    b.pin2_supported = fault != "pin"
    if fault == "index":
        b.holes = (0,)
        b.first_sector = 0
    if fault == "lost":

        def drop(c, h):
            if b.writes:
                b.tracks[c, h] = ()

        b.before_read = drop
    if fault == "slip":
        b.passive_writes = True
        b.before_write = lambda *_: b.set_rpm(299.4)
    with pytest.raises(OSError, match="sync timing" if fault == "slip" else None):
        d.write_mits_disk(image, confirm_overwrite=True)
    assert b.pin2 and not b.selected and not b.motor
    assert len(b.writes) == (1 if fault in ("lost", "slip") else 0)


@pytest.mark.parametrize("fault", ["trailer", "seek", "lost"])
def test_mounted_edit_requires_unchanged_medium_and_verified_readback(
    monkeypatch, fault
):
    from fatfloppy.core.controller import DiskController

    _, board, image = _drive(monkeypatch, native=True)
    controller = DiskController()
    assert controller.open_disk(
        "simulated",
        "PHYSICAL",
        drive_letter="1",
        drive_size="5.25",
        mits_format=image.format,
        allow_physical_writes=True,
    )
    driver = controller.driver
    assert not controller.write_block_reason
    if fault == "trailer":
        # Swap in a disk differing only outside the filesystem checksum.
        board.data = image.data[:-1] + bytes([image.data[-1] ^ 1])
        board.tracks.clear()
    elif fault == "seek":
        seek = driver.usb.seek

        def miss(cylinder, head):
            # The full comparison has finished at 34. Land on an adjacent
            # track on the next seek, even if it's back to the same track.
            if board.cylinder == 34:
                cylinder = (cylinder + 1) % 35
            return seek(cylinder, head)

        monkeypatch.setattr(driver.usb, "seek", miss)
    else:

        def damage(cylinder, head):
            if board.writes:
                board.tracks[cylinder, head] = ()

        board.before_read = damage

    with pytest.raises(OSError, match="update incomplete"):
        controller.import_file("/", "TEST", b"hello world")
    assert driver.read_only and not driver.image_data and not driver.mits_view
    assert not controller.filesystem
    with pytest.raises(PermissionError):
        driver.apply_mits_image(image.data)
    with pytest.raises(OSError, match="Reopen"):
        driver.read_frame(0, 0)
    controller.close_disk()
    assert sum(board.writes.values()) == (1 if fault == "lost" else 0)
    assert board.closed and not board.motor
