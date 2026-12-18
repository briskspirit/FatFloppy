"""A filesystem reset must not become a physical disk or image overwrite."""

import pytest

from fatfloppy.core.controller import DiskController

from .greaseweazle_board import SimulatedBoard

PROFILE = "ibm_3.5_720k"


@pytest.fixture
def mounted(monkeypatch, tmp_path):
    path = tmp_path / "disk.img"
    c = DiskController()
    assert c.format_disk_media(PROFILE, file_path=str(path))
    assert c.write_file("/OLD.TXT", b"keep data area")
    geometry = c.physical_format
    c.close_disk()
    board = SimulatedBoard(monkeypatch, geometry, path.read_bytes())
    assert c.open_disk(None, "physical", allow_physical_writes=True)
    assert not c.write_block_reason
    return c, board


@pytest.mark.parametrize(
    "name",
    [
        "mistyped_profile",
        "hdos_5.25_100k",
        "ibm_5.25_360k",
        "ibm_3.5_1.44m",
    ],
)
def test_format_refuses_unknown_unsupported_and_other_geometry(mounted, name):
    c, board = mounted
    assert not c.format_disk_media(name)
    assert not c.driver.dirty
    assert c.read_file("/OLD.TXT") == b"keep data area"
    c.close_disk()
    assert not board.writes


def test_format_refuses_image_path_while_drive_is_mounted(mounted, tmp_path):
    c, board = mounted
    target = tmp_path / "new.img"
    assert not c.format_disk_media(PROFILE, file_path=str(target))
    c.close_disk()
    assert not target.exists() and not board.writes


def test_format_preserves_pending_edits_before_geometry_change(mounted):
    c, board = mounted
    c.disk.write_sector(7, 0, 0, b"X" * 512)
    for name in ("ibm_3.5_1.44m", PROFILE):
        assert not c.format_disk_media(name)
        assert c.driver.dirty
        assert c.disk.read_sector(7, 0, 0) == b"X" * 512
        assert not board.writes
    c.close_disk()
    assert board.writes == {(7, 0): 1}


@pytest.mark.parametrize(
    "attr, value",
    [
        ("write_block_reason", "Ambiguous recording"),
        ("measured_rpm", 360),
        ("verify_writes", False),
    ],
)
def test_format_requires_verifiable_writable_layout(mounted, attr, value):
    c, board = mounted
    setattr(c.driver, attr, value)
    assert not c.format_disk_media(PROFILE)
    assert not c.driver.dirty
    c.close_disk()
    assert not board.writes


def test_format_preserves_data_area_and_verifies_metadata_only(mounted):
    c, board = mounted
    prior = c.disk.read_sector(0, 1, 5)
    assert prior.startswith(b"keep data area")
    assert c.format_disk_media(PROFILE)
    c.close_disk()
    assert board.writes == {(0, 0): 1, (0, 1): 1}
    assert c.open_disk(None, "physical")
    assert not c.list_directory()
    assert c.disk.read_sector(0, 1, 5) == prior
    c.close_disk()


def test_full_metadata_track_still_checks_for_disk_swap(mounted):
    c, board = mounted
    original = board.data
    swapped = bytearray(original)
    swapped[39] ^= 1  # A different volume serial with otherwise identical geometry.
    board.data = bytes(swapped)
    board.tracks.clear()
    assert not c.format_disk_media(PROFILE)
    assert not board.writes
    assert c.driver.dirty
    board.data = original
    board.tracks.clear()
    c.close_disk()
    assert board.writes == {(0, 0): 1, (0, 1): 1}


@pytest.mark.parametrize(
    "name",
    ["ibm_5.25_160k", "ibm_3.5_1.44m", "cpm_8_ssdd_imsai_mixed", "hdos_8_1m_dsdd"],
)
def test_blank_media_has_no_filesystem_to_reset(monkeypatch, name):
    c = DiskController()
    profile = c.known_formats[name]
    board = SimulatedBoard(monkeypatch, profile.physical_format, None)
    assert c.open_disk(
        None, "physical", drive_size=profile.media_sizes[0], allow_physical_writes=True
    )
    assert not c.format_disk_media(name)
    assert not c.driver.dirty
    c.close_disk()
    assert not board.writes
