"""North Star hardware operations through the real USB command layer."""

import pytest

from fatfloppy.core.drive_activity import report_drive_activity
from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.driver_factory import DriverFactory
from fatfloppy.core.northstar import NORTHSTAR_FORMATS, northstar_geometry

from .northstar_board import NorthStarBoard


def _drive(monkeypatch, recording="northstar.fm.ss", *, blank=False, step=1, rpm=300):
    size = NORTHSTAR_FORMATS[recording]
    pf = northstar_geometry(size)
    data = bytes(i % 251 for i in range(size))
    board = NorthStarBoard(
        monkeypatch,
        pf,
        None if blank else data,
        drive="1",
        step=step,
        rpm=rpm,
        first_sector=10,
    )
    driver = DriverFactory.create(
        "physical",
        "simulated",
        drive_size="5.25",
        drive_letter="1",
        double_step=step == 2,
        northstar_format=recording,
        drive_settings=DriveSettings(50000, 25000, 15, 1000, False),
    )
    return driver, board, data


@pytest.mark.parametrize(
    "recording,rpm,step",
    [
        ("northstar.fm.ss", 297, 1),
        ("northstar.mfm.ss", 303, 1),
        ("northstar.mfm.ds", 360, 2),
    ],
)
def test_capture_snapshot(monkeypatch, recording, rpm, step):
    driver, board, data = _drive(monkeypatch, recording, step=step, rpm=rpm)
    events = []
    original = board.delays
    with report_drive_activity(lambda *event: events.append(event)):
        driver.initialize()
    pf = board.pf
    assert driver.physical_format == pf
    assert driver.image_data == data and driver.read_only
    assert events[-1][1:] == (pf.cylinders, pf.cylinders)
    assert set(board.reads) == {
        (c * step, h) for c in range(35) for h in range(pf.logical_view_sides)
    }
    assert board.delay_writes[0][:4] == (50000, 25000, 15, 1000)
    assert board.delays == original and board.pin2_writes == [False, True]
    assert (
        not driver.allows_geometry_override and not driver.supports_in_place_formatting
    )
    driver.set_physical_format(pf)
    with pytest.raises(ValueError):
        driver.set_physical_format(northstar_geometry(89600 if step == 2 else 358400))
    assert (
        driver.run_track_batch(lambda: driver.read_sector(pf.cylinders - 1, 0, 9))
        == data[-pf.bytes_per_sector :]
    )
    assert driver.describe_sector(0, 0, 0).sector_id == 0
    if pf.cylinders == 70:
        assert (
            driver.describe_sector(35, 0, 0).detail
            == "North Star side 2 · physical cylinder 34"
        )
        assert (
            driver.describe_sector(69, 0, 9).detail
            == "North Star side 2 · physical cylinder 0"
        )
    with pytest.raises(ValueError):
        driver.read_sector(0, 0, 10)
    driver.read_only = False
    with pytest.raises(PermissionError):
        driver.write_sector(0, 0, 1, bytes(pf.bytes_per_sector))
    with pytest.raises(PermissionError), driver.formatting():
        pytest.fail("in-place formatting must be disabled")
    driver.close()
    assert board.closed and board.motor_starts == 1 and not board.writes


def test_stop_read_discards_partial_capture(monkeypatch):
    driver, board, _ = _drive(monkeypatch)
    cancellation = report_drive_activity(lambda *_: None, lambda: len(board.reads) >= 2)
    with cancellation, pytest.raises(InterruptedError):
        driver.initialize()
    assert board.closed and not board.motor and not board.selected
    assert not driver.initialized and not driver.image_data and not board.writes


@pytest.mark.parametrize(
    "failure", ["360", "missing", "soft", "short", "blank", "encoding"]
)
def test_refuse_invalid_recordings(monkeypatch, failure):
    driver, board, _ = _drive(
        monkeypatch, rpm=360 if failure == "360" else 300, blank=failure == "blank"
    )
    board.first_sector = 0
    if failure == "missing":
        board.holes = board.holes[:-1]
    elif failure == "soft":
        board.holes = (0,)
    elif failure == "short":
        board.holes = (*board.holes[:-1], board.ticks * 97 // 100)
    elif failure == "encoding":
        board.tracks[0, 0] = tuple(range(100, board.ticks, 120))
    with pytest.raises(OSError, match="300 RPM|11 pulses|No recorded flux|Unreadable"):
        driver.initialize()
    assert board.closed and not driver.initialized and not driver.image_data
    assert not board.writes and set(board.reads) == {(0, 0)}


@pytest.mark.parametrize("recording", NORTHSTAR_FORMATS)
def test_write_and_read_punched_blank(monkeypatch, recording):
    driver, board, data = _drive(monkeypatch, recording, blank=True, rpm=297)
    with pytest.raises(PermissionError):
        driver.write_northstar_disk(data, confirm_overwrite=True)
    driver.read_only = False
    with pytest.raises(PermissionError):
        driver.write_northstar_disk(data)
    with pytest.raises(ValueError):
        driver.write_northstar_disk(data[:-1], confirm_overwrite=True)
    assert not board.motor_starts
    driver.verify_writes = False  # optional IBM setting must not suppress verification
    driver.write_northstar_disk(data, confirm_overwrite=True)
    n = board.pf.cylinders
    assert board.hard_sector_ticks == [int(board.ticks / 10)] * n
    assert board.closed and not board.motor and not board.selected
    assert len(board.writes) == n and set(board.writes.values()) == {1}
    assert sum(board.reads.values()) == 1 + 3 * n
    # Decode the retained magnetic transitions with the simulator's independent decoder.
    order = [(i, 0) for i in range(35)]
    if n == 70:
        order.extend((i, 1) for i in reversed(range(35)))
    assert b"".join(board.recorded_track(*ch) for ch in order) == data
    driver.initialize()
    assert driver.image_data == data
    with pytest.raises(ValueError):
        driver.write_northstar_disk(data, confirm_overwrite=True)
    driver.close()


@pytest.mark.parametrize(
    "failure", ["soft", "rpm", "double_step", "protected", "lost_track", "overwrite"]
)
def test_write_failure_stops_at_first_problem(monkeypatch, failure):
    driver, board, data = _drive(
        monkeypatch,
        blank=True,
        rpm=360 if failure == "rpm" else 300,
        step=2 if failure == "double_step" else 1,
    )
    driver.read_only = False
    board.write_protected = failure == "protected"
    if failure == "soft":
        board.first_sector = 0
        board.holes = (0,)

    def damage(c, h):
        if failure == "lost_track" and board.writes:
            board.tracks[c, h] = ()
        elif failure == "overwrite" and len(board.writes) == 35 and c == 1:
            board.tracks[c, h] = board.tracks[2, 0]

    board.before_read = damage
    with pytest.raises(OSError):
        driver.write_northstar_disk(data, confirm_overwrite=True)
    expected = {"lost_track": 1, "overwrite": 35}.get(failure, 0)
    assert len(board.writes) == expected
    assert board.closed and not board.motor and not board.selected


@pytest.mark.parametrize("swap", [True, False], ids=["new disk", "bad write"])
def test_failed_update_locks_drive_and_forgets_snapshot(monkeypatch, swap):
    from fatfloppy.core.controller import DiskController

    from .test_nsdos_fs import image

    raw = bytes(image(256))
    board = NorthStarBoard(monkeypatch, northstar_geometry(len(raw)), raw)
    controller = DiskController()
    assert controller.open_disk(
        "simulated",
        "PHYSICAL",
        drive_size="5.25",
        northstar_format="northstar.fm.ss",
        allow_physical_writes=True,
    )
    driver = controller.driver
    assert not controller.write_block_reason
    driver.apply_northstar_image(raw)
    assert board.motor_starts == 1
    if swap:
        # A different disk with *identical directory and boot sectors*.
        board.data = raw[:-1] + bytes([raw[-1] ^ 255])
        board.tracks.clear()
    else:

        def drop_track(c, h):
            if board.writes:
                board.tracks[c, h] = ()

        board.before_read = drop_track
    with pytest.raises(OSError, match="Disk changed" if swap else "No recorded flux"):
        driver.apply_northstar_image(raw[:6000] + b"X" + raw[6001:])
    assert len(board.writes) == (0 if swap else 1)
    assert not driver.image_data and driver.read_only and not driver.dirty
    with pytest.raises(OSError, match="Reopen"):
        driver.read_sector(0, 0, 0)
    with pytest.raises(PermissionError):
        driver.apply_northstar_image(raw)
    controller.close_disk()
    assert board.closed and board.motor_starts == 2


def test_loss_of_index_after_measurement_has_a_firmware_deadline(monkeypatch):
    driver, board, _ = _drive(monkeypatch)
    stream = board._read_stream

    def lose_index(track, ticks, indices):
        if indices:
            assert ticks == board.sample_freq // 2
            # Keep delivering flux but stop reporting hard-sector edges.
            board.first_sector = 0
            board.holes = (0,)
        return stream(track, ticks, indices)

    board._read_stream = lose_index
    with pytest.raises(OSError, match="11 pulses"):
        driver.initialize()
    assert board.closed and not board.motor and not board.writes


def test_older_firmware_can_read_but_never_issues_writes(monkeypatch):
    from fatfloppy.core.controller import DiskController

    from .test_nsdos_fs import image

    driver, board, data = _drive(monkeypatch)
    board.firmware = (1, 5)
    driver.read_only = False
    with pytest.raises(PermissionError, match="firmware 1.6"):
        driver.write_northstar_disk(data, confirm_overwrite=True)
    assert board.closed and board.motor_starts == 0
    board.data = bytes(image(256))
    c = DiskController()
    assert c.open_disk(
        "simulated",
        "PHYSICAL",
        drive_letter="1",
        drive_size="5.25",
        northstar_format="northstar.fm.ss",
        allow_physical_writes=True,
    )
    assert "firmware 1.6" in c.write_block_reason
    assert c.driver.image_data == board.data
    with pytest.raises(PermissionError):
        c.import_file("/", "NEW", b"hello")
    c.close_disk()
    assert not board.writes and board.motor_starts == 1 and board.closed


@pytest.mark.parametrize("recording", ["northstar.fm.ss", "northstar.mfm.ss"])
def test_writes_check_fb_timing_even_when_every_byte_decodes(monkeypatch, recording):
    driver, board, data = _drive(monkeypatch, recording, blank=True)
    driver.read_only = False
    board.passive_writes = True
    # A 0.55% slowdown *during* a track advances its last FB sync by
    # almost 1 ms. GW can still find it with a whole-sector search.
    board.before_write = lambda *_: board.set_rpm(298.35)
    with pytest.raises(OSError, match="sync timing"):
        driver.write_northstar_disk(data, confirm_overwrite=True)
    assert board.closed and len(board.writes) == 1


def test_fresh_spindle_measurement_at_each_write(monkeypatch):
    driver, board, data = _drive(monkeypatch, blank=True)
    driver.read_only = False

    def speed_changed(c, _head):
        if c == 34 and not board.writes:
            board.set_rpm(298.35)

    board.before_read = speed_changed
    driver.write_northstar_disk(data, confirm_overwrite=True)
    assert len(board.writes) == 35
    assert board.hard_sector_ticks == [int(board.ticks / 10)] * 35


@pytest.mark.parametrize("recording", ["northstar.fm.ss", "northstar.mfm.ss"])
def test_fit_records_to_nonuniform_holes(monkeypatch, recording):
    driver, board, data = _drive(monkeypatch, recording, blank=True)
    # Hole 5 is half a millisecond late. Equal-sized records would arrive
    # before our controller timing guard despite a perfect 300 RPM spindle.
    holes = list(board.holes)
    holes[5] += board.sample_freq // 2000
    board.holes = tuple(holes)
    driver.read_only = False
    driver.write_northstar_disk(data, confirm_overwrite=True)
    assert len(board.writes) == 35
    assert b"".join(board.recorded_track(c, 0) for c in range(35)) == data
    driver.initialize()
    assert driver.image_data == data
    driver.close()


def test_bad_second_sync_cannot_pass_mfm_verification(monkeypatch):
    driver, board, data = _drive(monkeypatch, "northstar.mfm.ss", blank=True)
    driver.read_only = False

    def damage_second_fb(c, h):
        if board.writes:
            # Replace the penultimate data bit of the second FB with a clock
            # transition (F9). Every payload and check byte remains correct.
            cells = board.tracks[c, h]
            at = (35 * 16 + 14) * 48  # 24 MHz at 2 µs per cell
            cells[cells.index(at)] -= 48

    board.before_read = damage_second_fb
    with pytest.raises(OSError, match="second North Star sync"):
        driver.write_northstar_disk(data, confirm_overwrite=True)
    assert len(board.writes) == 1 and board.closed
