"""Read-only drive diagnostics through the pinned USB client and real codecs."""

from dataclasses import replace
from itertools import accumulate
from pathlib import Path

import pytest
from greaseweazle import usb

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drive_activity import report_drive_activity
from fatfloppy.core.drive_diagnostics import run_drive_diagnostics
from fatfloppy.core.drive_presets import timing_presets
from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.h17_recording import h17_geometry
from fatfloppy.core.mits_recording import mits_geometry
from fatfloppy.core.northstar import NORTHSTAR_FORMATS, northstar_geometry

from .greaseweazle_board import SimulatedBoard, _index
from .h17_board import H17Board
from .mits_board import FD400Board, MiniDiskBoard, MITSBoard
from .northstar_board import NorthStarBoard
from .timed_soft_board import MODELS, TimedSoftBoard


@pytest.fixture(autouse=True)
def forbid_writes(monkeypatch):
    """Fail even on an attempted write that the medium would reject."""
    original = usb.Unit._send_cmd

    def checked(unit, data):
        assert data[0] not in (usb.Cmd.WriteFlux, usb.Cmd.EraseFlux)
        return original(unit, data)

    monkeypatch.setattr(usb.Unit, "_send_cmd", checked)


@pytest.fixture
def floppy():
    return DiskController().known_formats["ibm_5.25_360k"].physical_format


def _closed(board):
    assert board.closed and not board.motor and not board.selected
    assert not board.writes and not board._writing
    assert board.motor_starts == 1


@pytest.mark.parametrize(
    "name,size",
    [
        ("Tandon TM100-1 / -2", "5.25"),
        ("Panasonic JU-475-2", "5.25"),
        ("TEAC FD-35HFN-22", "3.5"),
        ("Shugart SA800 / SA801", "8"),
    ],
)
def test_timed_seek_reversal_and_side_switch(monkeypatch, name, size):
    model = next(m for m in MODELS if m.preset == name)
    pf = DiskController().known_formats[model.recording].physical_format
    board = TimedSoftBoard(monkeypatch, pf, bytes(pf.total_bytes), model, drive="2")
    board.write_protected = True
    # A read does not require write-delay support on older firmware.
    initial = board.delays = board.delays[:5]
    events = []
    with report_drive_activity(lambda *a: events.append(a)):
        report = run_drive_diagnostics(
            "simulated",
            "2",
            size,
            drive_settings=timing_presets(size)[name],
            check_head_1=model.heads == 2,
        )
    assert not report.warnings
    assert f"{model.rpm:.1f} RPM" in report.summary
    assert "firmware 1.6" in report.details and "pin 28 low" in report.details
    assert "5 turns" in report.details and "0.00% peak-to-peak" in report.details
    assert "C1/H0 · " in report.details
    assert "C0/H0 on return · " in report.details
    assert board.reversals == 1 and board.steps == 2
    assert board.reads[0, 0] == 2 and board.reads[1, 0] == 1
    assert board.side_changes == (2 if model.heads == 2 else 0)
    if model.heads == 2:
        assert "C0/H1 · " in report.details
    assert events[-1][1] == events[-1][2] == 2 + model.heads
    assert (board.cylinder, board.head) == (0, 0)
    assert board.delays == initial and not board.pin2_writes
    _closed(board)


def test_double_step_ids_and_explicit_pin_2(monkeypatch, floppy):
    board = SimulatedBoard(
        monkeypatch, floppy, bytes(floppy.total_bytes), rpm=360, step=2
    )
    report = run_drive_diagnostics(
        None, "A", "5.25", double_step=True, drive_settings=DriveSettings(pin2=False)
    )
    assert not report.warnings and "360.0 RPM" in report.summary
    assert "pin 28 high" in report.details and "physical cylinder 2" in report.details
    assert "C1/H0 · " in report.details
    assert board.reads == {(0, 0): 2, (2, 0): 1}
    assert board.pin2_writes == [False, True]
    _closed(board)


def test_sensor_unavailable_and_unformatted_media(monkeypatch, floppy):
    board = SimulatedBoard(monkeypatch, floppy, None)
    board.pin28_supported = False
    report = run_drive_diagnostics(None, "A", "5.25")
    assert "300.0 RPM" in report.summary and "Track zero cleared" in report.details
    assert "pin 28" not in report.details
    assert "unavailable" in report.warnings[0] and "No CRC-valid" in report.warnings[1]
    _closed(board)


def test_misaddressed_seek_and_head_are_reported(monkeypatch, floppy):
    board = SimulatedBoard(monkeypatch, floppy, bytes(floppy.total_bytes))
    # Physical select lines changed, but the same track is returned each time.
    source = board._source_track
    monkeypatch.setattr(board, "_source_track", lambda *_: source(0, 0))
    report = run_drive_diagnostics(None, "A", "5.25", check_head_1=True)
    assert "Track zero cleared" in report.details
    assert "Expected C1/H0, found C0/H0" in report.warnings[0]
    assert "Expected C0/H1, found C0/H0" in report.warnings[1]
    _closed(board)


def test_no_index_reports_firmware_and_skips_seek(monkeypatch, floppy):
    board = SimulatedBoard(monkeypatch, floppy, None)
    board.no_index = True
    report = run_drive_diagnostics(None, "A", "5.25")
    assert "firmware 1.6" in report.details
    assert "No index" in report.warnings[0] and "RPM" not in report.summary
    assert not board.reads and board.cylinder == 0
    _closed(board)


def test_lost_index_after_first_pulse_keeps_partial_results(monkeypatch, floppy):
    board = SimulatedBoard(monkeypatch, floppy, None)

    def truncate(track, ticks, indices):
        assert indices == 6 and 2 * board.sample_freq < ticks < 3 * board.sample_freq
        return b"\x01" + track[0] + b"\x60" * 100 + b"\x00"

    monkeypatch.setattr(board, "_read_stream", truncate)
    report = run_drive_diagnostics(None, "A", "5.25")
    assert "speed unavailable" in report.summary
    assert "firmware 1.6" in report.details and "index intervals" in report.warnings[0]
    assert board.reads == {(0, 0): 1}
    _closed(board)


def test_stuck_track_zero_stops_motion(monkeypatch, floppy):
    board = SimulatedBoard(monkeypatch, floppy, bytes(floppy.total_bytes))
    original = usb.Unit.get_pin

    def stuck(unit, pin):
        return False if pin == 26 else original(unit, pin)

    monkeypatch.setattr(usb.Unit, "get_pin", stuck)
    report = run_drive_diagnostics(None, "A", "5.25")
    assert "Track0 signal asserted" in report.warnings[0]
    assert "cleared" not in report.details and board.reads == {(0, 0): 1}
    _closed(board)


@pytest.mark.parametrize(
    "speeds",
    [
        (330,) * 5,
        (300, 291, 309, 300, 300),
        # One out-of-tolerance turn can hide behind a plausible average.
        (290, 296, 296, 296, 296),
        (365, 365, 371, 365, 365),
        # The spread exceeds 3% of nominal even though every turn is in range.
        (299.92, 308.97, 308.97, 308.97, 308.97),
    ],
)
def test_off_speed_or_unstable_spindle(monkeypatch, floppy, speeds):
    board = SimulatedBoard(monkeypatch, floppy, None)
    # A partial delay followed by five complete turns in real USB encoding.
    periods = [round(board.sample_freq * 60 / rpm) for rpm in speeds]
    wire = b"".join(_index(t) for t in accumulate([1234] + periods)) + b"\0"
    monkeypatch.setattr(board, "_read_stream", lambda *_: wire)
    report = run_drive_diagnostics(None, "A", "5.25")
    assert "3%" in report.warnings[0] and "5 turns" in report.details
    assert f"{min(speeds):.1f}–{max(speeds):.1f} RPM" in report.details
    assert board.reads == {(0, 0): 1}
    _closed(board)


@pytest.mark.parametrize(
    "recording,phase,source",
    [
        ("mits.mini", 16, "cpm22at11_mini_5inch.dsk"),
        ("mits.8", 31, "lifeboat_cpm22_8inch.dsk"),
    ],
)
def test_altair_real_frames_index_and_no_tg43(monkeypatch, recording, phase, source):
    pf = mits_geometry(recording)
    data = (Path(__file__).parents[1] / "resources" / "mits" / source).read_bytes()
    if recording == "mits.8":
        board = FD400Board(monkeypatch, pf, data, first_sector=phase, cold=True)
        settings = replace(timing_presets("8", recording)["Pertec FD400"], tg43=True)
    else:
        board = MiniDiskBoard(monkeypatch, pf, data, first_sector=phase)
        settings = timing_presets("5.25", recording)["Altair 88-MDS"]
    board.firmware = (1, 5)
    report = run_drive_diagnostics(
        None,
        "2",
        "8" if recording == "mits.8" else "5.25",
        drive_settings=settings,
        mits_format=recording,
        check_head_1=True,
    )
    assert len(report.warnings) == 1 and "firmware 1.6" in report.warnings[0]
    assert f"{board.sectors + 1} pulses per turn" in report.details
    assert f"{pf.rpm:.1f} RPM" in report.summary
    assert report.details.count("track decoded") == 3
    assert "track byte 0x81 in every frame" in report.details and board.steps == 2
    assert "Skipped head 1" in report.details and not board.pin2_writes
    assert board.reads == {(0, 0): 3, (1, 0): 1}
    _closed(board)


def test_valid_altair_flux_can_still_be_the_wrong_track(monkeypatch):
    data = (
        Path(__file__).parents[1] / "resources/mits/synthetic_altair_mini.dsk"
    ).read_bytes()
    board = MITSBoard(monkeypatch, mits_geometry("mits.mini"), data)
    source = board._source_track
    monkeypatch.setattr(board, "_source_track", lambda *_: source(0, 0))
    report = run_drive_diagnostics(None, "A", "5.25", mits_format="mits.mini")
    assert "do not confirm track 1" in report.warnings[0]
    assert "track byte 0x81" not in report.details
    _closed(board)


@pytest.mark.parametrize("recording", ["h17.40.ds", "northstar.mfm.ds"])
def test_ten_hole_recordings_need_correct_side_mapping(monkeypatch, recording):
    if recording.startswith("h17"):
        pf = h17_geometry(recording)
        mechanism = H17Board
        selection = {"h17_format": recording}
    else:
        pf = northstar_geometry(NORTHSTAR_FORMATS[recording])
        mechanism = NorthStarBoard
        selection = {"northstar_format": recording}
    board = mechanism(monkeypatch, pf, bytes(pf.total_bytes), first_sector=9)
    report = run_drive_diagnostics(None, "A", "5.25", check_head_1=True, **selection)
    assert not report.warnings and "10 hard sectors" in report.summary
    assert "11 pulses per turn" in report.details and "20.00 ms" in report.details
    assert "North Star or Heathkit H17" in report.details
    assert report.details.count("track decoded") == 4
    if mechanism is H17Board:
        assert "recorded track ID 2" in report.details
        assert "recorded track ID 1" in report.details
    assert board.reads == {(0, 0): 3, (1, 0): 1, (0, 1): 1}
    _closed(board)


@pytest.mark.parametrize("change", ["northstar_wrong_track", "h17_volume"])
def test_hard_sector_return_seek_compares_successful_decodes(monkeypatch, change):
    if change == "northstar_wrong_track":
        selection = {"northstar_format": "northstar.mfm.ds"}
        pf = northstar_geometry(NORTHSTAR_FORMATS["northstar.mfm.ds"])
        data = bytes(5120) + b"X" * (pf.total_bytes - 5120)
        board = NorthStarBoard(monkeypatch, pf, data)
    else:
        selection = {"h17_format": "h17.40.ss"}
        pf = h17_geometry("h17.40.ss")
        board = H17Board(monkeypatch, pf, bytes(pf.total_bytes))

    def change_on_return(c, h):
        if (c, h) != (0, 0) or board.reads[c, h] != 3:
            return
        if change == "northstar_wrong_track":
            # North Star sectors carry no cylinder address.
            board.tracks[c, h] = board.tracks[1, 0]
        else:
            # The payload is identical but a valid H17 header changed.
            board.volumes = b"\x01" + board.volumes[1:]
            del board.tracks[c, h]

    board.before_read = change_on_return
    report = run_drive_diagnostics(None, "A", "5.25", **selection)
    assert report.details.count("track decoded") == 3
    assert len(report.warnings) == 1 and "Track zero changed" in report.warnings[0]
    _closed(board)


@pytest.mark.parametrize("mode", ["auto", "wrong", "missing", "blank", "speed"])
def test_hard_sector_mismatch_does_not_guess_heads_or_filesystem(monkeypatch, mode):
    board = H17Board(
        monkeypatch,
        h17_geometry("h17.40.ss"),
        None,
        rpm=360 if mode == "speed" else 300,
    )
    options = {"h17_format": "h17.40.ss"}
    if mode == "auto":
        options = {}
    elif mode == "wrong":
        options = {"mits_format": "mits.mini"}
    elif mode == "missing":
        board.holes = board.holes[:-1]
    report = run_drive_diagnostics(None, "A", "5.25", **options)
    if mode == "missing":
        assert "Unrecognized index pattern" in report.warnings[0]
        assert "RPM" not in report.summary
    else:
        assert "10 hard sectors" in report.summary
        hint = {
            "auto": "Select the matching",
            "wrong": "expects 16 hard sectors",
            "blank": "No recorded H17 flux",
            "speed": "needs 300 RPM",
        }[mode]
        assert hint in report.warnings[0]
    assert not board.pin2_writes and "track decoded" not in report.details
    if mode != "blank":
        assert board.reads == {(0, 0): 2}
    _closed(board)


@pytest.mark.parametrize("hard", [False, True])
def test_cancel_between_real_usb_reads_restores_settings(monkeypatch, floppy, hard):
    if hard:
        board = H17Board(monkeypatch, h17_geometry("h17.40.ss"), None)
    else:
        board = SimulatedBoard(monkeypatch, floppy, None)
    initial = board.delays
    settings = DriveSettings(pin2=False, step_us=12000)
    activity = report_drive_activity(lambda *_: None, lambda: bool(board.reads))
    with activity, pytest.raises(InterruptedError, match="canceled"):
        run_drive_diagnostics(None, "A", "5.25", drive_settings=settings)
    assert board.delays == initial and board.pin2_writes == [False, True]
    assert board.reads == {(0, 0): 1}
    _closed(board)


def test_usb_loss_during_hard_sector_seek_propagates(monkeypatch):
    pf = h17_geometry("h17.40.ss")
    board = H17Board(monkeypatch, pf, bytes(pf.total_bytes))

    def fail(c, _h):
        if c == 1:
            raise TimeoutError("simulated disconnection")

    board.before_read = fail
    with pytest.raises(TimeoutError, match="disconnection"):
        run_drive_diagnostics(None, "A", "5.25", h17_format="h17.40.ss")
    assert board.reads == {(0, 0): 2, (1, 0): 1}
    _closed(board)


def test_invalid_or_canceled_request_never_opens_port(monkeypatch, floppy):
    board = SimulatedBoard(monkeypatch, floppy, None)
    with pytest.raises(ValueError):
        run_drive_diagnostics(None, "4", "5.25")
    with pytest.raises(ValueError):
        run_drive_diagnostics(None, "A", "3.5", double_step=True)
    with pytest.raises(ValueError):
        run_drive_diagnostics(None, "A", "8", northstar_format="northstar.fm.ss")
    activity = report_drive_activity(lambda *_: None, lambda: True)
    with activity, pytest.raises(InterruptedError):
        run_drive_diagnostics(None, "A", "5.25")
    assert not hasattr(board, "device")


def test_track_zero_payloads_must_match_on_return(monkeypatch, floppy):
    board = SimulatedBoard(monkeypatch, floppy, bytes(floppy.total_bytes))

    def change_data(c, h):
        if (c, h) == (0, 0) and board.reads[c, h] == 2:
            board.data = b"X" + board.data[1:]
            board.tracks[c, h] = board._source_track(c, h)

    board.before_read = change_data
    report = run_drive_diagnostics(None, "A", "5.25")
    assert "Track zero changed" in report.warnings[0]
    assert "9 IBM sectors with valid CRCs" in report.details
    _closed(board)
