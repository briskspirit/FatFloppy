"""Exercise timing and pin 2 at the USB command boundary."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drive_settings import (
    DriveSettings,
    DriveSettingsError,
    temporary_drive_settings,
)

from .greaseweazle_board import SimulatedBoard

TIMES = (50000, 25000, 15, 1000)


def media(monkeypatch, tmp_path):
    c = DiskController()
    path = tmp_path / "slow.img"
    assert c.format_disk_media("ibm_5.25_360k", file_path=str(path))
    pf = c.physical_format
    c.close_disk()
    return SimulatedBoard(monkeypatch, pf, path.read_bytes(), drive="1")


@pytest.mark.parametrize("count", [5, 6, 7, 8])
def test_override_and_restore_each_supported_delay_block(monkeypatch, tmp_path, count):
    board = media(monkeypatch, tmp_path)
    board.timeout = 10
    original = board.delays = (500, 3000, 27, 700, *board.delays[4:count])
    board.pin2 = previous = count % 2 == 0
    settings = DriveSettings(*TIMES, pin2=not previous)
    during = []

    def observe(*_):
        during.append((board.delays, board.pin2, board.timeout))

    board.before_read = board.before_write = observe
    c = DiskController()
    assert c.open_disk(
        None,
        "physical",
        "1",
        "5.25",
        drive_settings=settings,
        allow_physical_writes=True,
    )
    assert board.delays == original and board.pin2 is previous and board.timeout == 10
    assert c.driver.measured_rpm == 300
    assert c.write_file("/TEST.TXT", b"drive settings")
    c.close_disk()
    assert board.closed and board.writes
    assert board.delays == original and board.pin2 is previous and board.timeout == 10
    assert during
    for delays, pin, timeout in during:
        assert delays == TIMES + original[4:]
        assert pin is not previous
        assert 10 < timeout < 40
    assert board.delay_writes == [TIMES + original[4:], original] * board.motor_starts
    assert board.pin2_writes == [not previous, previous] * board.motor_starts


def test_unselected_options_are_untouched(monkeypatch, tmp_path):
    board = media(monkeypatch, tmp_path)
    board.pin2_supported = False
    original = board.delays
    c = DiskController()
    assert c.open_disk(None, "physical", "1", "5.25")
    c.close_disk()
    assert not board.delay_writes and not board.pin2_writes
    assert c.open_disk(
        None, "physical", "1", "5.25", drive_settings=DriveSettings(step_us=25000)
    )
    c.close_disk()
    assert board.delay_writes[0] == (original[0], 25000, *original[2:])
    assert board.delays == original
    assert not board.pin2_writes


def test_unknown_pin_state_stops_before_the_first_spin(monkeypatch, tmp_path):
    board = media(monkeypatch, tmp_path)
    board.pin2_supported = False
    c = DiskController()
    assert not c.open_disk(
        None, "physical", "1", "5.25", drive_settings=DriveSettings(*TIMES, pin2=False)
    )
    assert "Cannot read pin 2" in c.last_open_error
    assert board.closed and not board.motor_starts
    assert not board.pin2_writes and not board.delay_writes


def test_no_index_restores_timing_and_pin_before_releasing_port(monkeypatch, tmp_path):
    board = media(monkeypatch, tmp_path)
    board.no_index = True
    before = board.delays
    c = DiskController()
    assert not c.open_disk(
        None, "physical", "1", "5.25", drive_settings=DriveSettings(*TIMES, pin2=False)
    )
    assert "No index" in c.last_open_error
    assert board.closed and board.pin2 and board.delays == before
    assert board.pin2_writes == [False, True]


def test_partial_application_rolls_back_and_restore_errors_are_reported(
    monkeypatch, tmp_path
):
    board = media(monkeypatch, tmp_path)
    original = board.delays
    unit = board.connect(None)
    write = unit.set_pin

    def lost_ack(pin, level):
        write(pin, level)
        if not level:
            raise OSError("lost ack")

    monkeypatch.setattr(unit, "set_pin", lost_ack)
    with (
        pytest.raises(DriveSettingsError, match="Cannot set pin 2"),
        temporary_drive_settings(unit, DriveSettings(*TIMES, pin2=False)),
    ):
        pytest.fail("drive started with partial configuration")
    assert board.pin2 and board.delays == original

    monkeypatch.setattr(unit, "set_pin", write)
    with (
        pytest.raises(DriveSettingsError, match="restore pin 2"),
        temporary_drive_settings(unit, DriveSettings(*TIMES, pin2=False)),
    ):
        board.pin2_supported = False
    assert board.delays == original
    board.close()


@pytest.mark.parametrize(
    "params",
    [
        {"step_us": -1},
        {"motor_ms": 65536},
        {"select_us": 3.5},
        {"settle_ms": True},
        {"pin2": "DD"},
    ],
)
def test_reject_invalid_device_options(params):
    with pytest.raises(ValueError):
        DriveSettings(**params)


def test_tg43_never_overrides_static_pin_settings(monkeypatch, tmp_path):
    for pin in (False, True):
        with pytest.raises(ValueError, match="TG43"):
            DriveSettings(pin2=pin, tg43=True)
    settings = DriveSettings(tg43=True)
    assert settings.active and "TG43" in settings.summary
    board = media(monkeypatch, tmp_path)
    with temporary_drive_settings(board.connect(None), settings):
        assert not board.pin2_writes
    assert not board.pin2_writes


@pytest.mark.parametrize("pre,post", [(100, 1000), (250, 1450), (100, 1450)])
def test_minimum_write_guards_never_shorten_delays(monkeypatch, tmp_path, pre, post):
    board = media(monkeypatch, tmp_path)
    original = board.delays = (*board.delays[:5], pre, post, board.delays[7])
    settings = DriveSettings(min_pre_write_us=150, min_post_write_us=1200)
    unit = board.connect(None)
    with temporary_drive_settings(unit, settings):
        assert board.delays == (
            *original[:5],
            max(pre, 150),
            max(post, 1200),
            original[7],
        )
    assert board.delays == original
    assert len(board.delay_writes) == (2 if pre < 150 or post < 1200 else 0)
    unit.ser.close()


@pytest.mark.parametrize("count,label", [(5, "pre-write"), (6, "post-write")])
def test_missing_write_guard_fails_before_any_override(
    monkeypatch, tmp_path, count, label
):
    board = media(monkeypatch, tmp_path)
    board.delays = board.delays[:count]
    settings = DriveSettings(
        step_us=15000, pin2=False, min_pre_write_us=150, min_post_write_us=1200
    )
    unit = board.connect(None)
    with (
        pytest.raises(DriveSettingsError, match=label),
        temporary_drive_settings(unit, settings),
    ):
        pytest.fail("unsupported timing applied")
    assert not board.delay_writes and not board.pin2_writes and not board.motor_starts
    unit.ser.close()
