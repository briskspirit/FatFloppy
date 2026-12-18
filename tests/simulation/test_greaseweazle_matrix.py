"""Optional offline Greaseweazle sweep for every distinct eligible recording.

Run from the project root with the test dependencies and FatFloppy installed::

    python -m pytest -o addopts= -v tests/simulation

This suite lives outside the default tests/software collection. It sends USB
commands only to SimulatedBoard. The test uses the installed Greaseweazle codec
to decode and verify synthetic media. It cannot qualify real drives, determine
bootability, or establish the historical accuracy of a profile.
"""

import struct

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import supports_physical_profile
from fatfloppy.core.filesystem_registry import FilesystemRegistry
from tests.software.greaseweazle_board import SimulatedBoard


def _profiles():
    # Aliases such as cpm_8_sssd_250k refer to the same recording.
    profiles = {
        p.name: p
        for p in FilesystemRegistry.get_all_formats().values()
        if supports_physical_profile(p)
    }
    return [profiles[name] for name in sorted(profiles)]


def _with_h37_geometry(image, cylinders):
    """Add the HDOS 3 label fields absent from an image-only format."""
    data = bytearray(image)
    label = memoryview(data)[9 * 256 : 10 * 256]
    assert cylinders in (40, 80)
    assert label[7] == (4 if cylinders == 40 else 8)
    # Version, RGT block, volume sectors, sector bytes, DS/96tpi flags.
    struct.pack_into(
        "<BHHHB", label, 9, 0x30, 10, cylinders * 20, 256, 1 if cylinders == 40 else 3
    )
    label[79] = 10  # Sectors per track.
    return bytes(data)


@pytest.mark.slow
@pytest.mark.parametrize("profile", _profiles(), ids=lambda p: p.name)
def test_edit_and_reopen_recording(monkeypatch, tmp_path, profile):
    name = profile.name
    path = tmp_path / "source.img"
    original = b"S" * 512
    replacement = bytes(range(256)) * 5
    source = DiskController()
    assert source.format_disk_media(name, file_path=str(path))
    assert source.write_file("/HELLO.TXT", original)
    source.close_disk()

    size = profile.media_sizes[0]
    drive = {"3.5": "A", "5.25": "B", "8": "1"}[size]
    pf = profile.physical_format
    data = path.read_bytes()
    board = SimulatedBoard(monkeypatch, pf, data, drive=drive)
    physical = (None, "physical", drive, size)
    c = DiskController()
    assert c.open_disk(*physical, allow_physical_writes=True)
    assert c.read_file("/HELLO.TXT") == original
    assert not board.writes
    selection = None
    if name in {"hdos_5.25_200k_dssd", "hdos_5.25_400k_dssd"}:
        # The same first tracks can belong to a 40- or 80-cylinder H37.
        # Automatic probing must leave the disk untouched in this case.
        assert "Multiple physical profiles" in (c.write_block_reason or "")
        with pytest.raises(PermissionError):
            c.write_file("/HELLO.TXT", replacement)
        c.close_disk()
        assert not board.writes
        selection = {"format_name": name}
        assert c.open_disk(*physical, format_info=selection, allow_physical_writes=True)
        assert "H37" in (c.write_block_reason or "")
        with pytest.raises(PermissionError):
            c.write_file("/HELLO.TXT", replacement)
        c.close_disk()
        assert not board.writes

        # Explicit selection alone is insufficient. Insert a second simulated
        # disk whose on-media label confirms the requested recording.
        board = SimulatedBoard(
            monkeypatch, pf, _with_h37_geometry(data, pf.cylinders), drive=drive
        )
        assert c.open_disk(*physical, format_info=selection, allow_physical_writes=True)
        assert c.read_file("/HELLO.TXT") == original
    else:
        assert c.detect_format()[0] == name
    assert not board.writes
    assert not c.write_block_reason
    assert c.write_file("/HELLO.TXT", replacement)
    c.close_disk()
    assert board.writes and board.closed and not board.selected and not board.motor

    # Reopen in a new controller so persisted flux is the only way the edit
    # can survive. Default read-only access must leave all tracks untouched.
    writes = board.writes.copy()
    fresh = DiskController()
    assert fresh.open_disk(*physical, format_info=selection)
    assert fresh.driver.read_only
    assert fresh.read_file("/HELLO.TXT") == replacement
    fresh.close_disk()
    assert board.writes == writes and board.closed
