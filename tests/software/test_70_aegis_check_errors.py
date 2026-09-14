"""Unavailable AEGIS allocation metadata cannot yield a successful check."""

import logging
import struct
from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController

DISK5 = Path(__file__).parents[1] / "resources" / "APOLLO" / "disk5.img"
ROOT_NAMES = ["SYSBOOT", "SYS", "COM", "BSCOM", "DOMAIN_EXAMPLES"]


@pytest.fixture
def open_copy(tmp_path):
    controllers = []

    def open_image(raw):
        path = tmp_path / f"aegis-{len(controllers)}.img"
        path.write_bytes(raw)
        controller = DiskController()
        assert controller.open_disk(str(path), disk_type="auto")
        controllers.append(controller)
        assert controller.filesystem.filesystem_type == "APOLLO_AEGIS"
        return controller.filesystem, path

    yield open_image
    for controller in controllers:
        controller.close_disk()


def assert_failed_check_preserves_browsing(fs, caplog, original):
    caplog.clear()
    with caplog.at_level(logging.INFO):
        assert fs.check() is False
        # Cached disk-map/accounting calls must not turn a failed check green.
        assert fs.get_disk_map_layout()
        assert fs.get_allocated_units()
        assert fs.check() is False
    assert "0 mismatches" not in caplog.text
    assert any("BAT" in record.message for record in caplog.records)
    assert [entry.name for entry in fs.list_directory("/")] == ROOT_NAMES
    assert fs.read_file("/SYSBOOT") == original[2 * 1024 : 12 * 1024]
    assert fs.list_directory("/SYS")


@pytest.mark.parametrize("pointer", [1232, 0xFFFFFFFF])
@pytest.mark.parametrize("prime_cache", [False, True])
def test_out_of_volume_bat_fails_check_without_preventing_recovery(
    open_copy, caplog, pointer, prime_cache
):
    raw = bytearray(DISK5.read_bytes())
    lv_block = struct.unpack_from(">I", raw, 0x3C)[0]
    struct.pack_into(">I", raw, lv_block * 1024 + 0x34, pointer)
    fs, path = open_copy(raw)
    with pytest.raises(ValueError, match="BAT bitmap out of volume range"):
        fs._bat_bits()
    if prime_cache:
        assert fs.get_disk_map_layout()
    assert_failed_check_preserves_browsing(fs, caplog, raw)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("error_type", [OSError, ValueError, IndexError])
@pytest.mark.parametrize("prime_cache", [False, True])
def test_bat_read_failure_stays_unavailable_across_cached_accounting(
    open_copy, caplog, monkeypatch, error_type, prime_cache
):
    raw = DISK5.read_bytes()
    fs, path = open_copy(raw)

    def unreadable():
        raise error_type("injected BAT read failure")

    monkeypatch.setattr(fs, "_bat_bits", unreadable)
    if prime_cache:
        assert fs.get_disk_map_layout()
    assert_failed_check_preserves_browsing(fs, caplog, raw)
    assert path.read_bytes() == raw


def test_readable_bat_still_reports_verified_zero_mismatches(open_copy, caplog):
    fs, _path = open_copy(DISK5.read_bytes())
    assert fs.get_disk_map_layout()
    with caplog.at_level(logging.INFO):
        assert fs.check() is True
    assert "0 mismatches" in caplog.text
