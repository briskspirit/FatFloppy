"""A successful conversion must not invent data to fill a capture hole."""

from dataclasses import replace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.image_verification import verify_conversion

from .greaseweazle_media import MemoryDrive
from .imd_fixtures import encode_imd
from .test_td0_inspection import _open, _record


def _capture(tmp_path, kind):
    payloads = [b"A" * 128, bytes(128)]
    if kind == "imd":
        raw = encode_imd([{"cylinder": 0, "ids": [1, 2], "payloads": payloads}])
        # IMD type 0 carries neither data nor a fill byte.
        raw = raw[:-129] + b"\x00"
        path = tmp_path / "source.imd"
        path.write_bytes(raw)
    else:
        flags = {"omitted": 0x10, "suspect": 0x02}.get(kind, 0)
        block = b"\x00" if kind == "short" else None
        _open(
            tmp_path,
            _record(1, payloads[0]),
            _record(2, payloads[1], flags=flags, block=block),
        )
        path = tmp_path / "inspect.td0"
    return path, path.read_bytes()


@pytest.mark.parametrize(
    "kind,target_type",
    [
        ("imd", "IMG"),
        ("omitted", "IMG"),
        ("omitted", "IMD"),
        ("short", "IMG"),
        ("short", "IMD"),
    ],
)
def test_synthetic_padding_never_reaches_converted_image(tmp_path, kind, target_type):
    source, original = _capture(tmp_path, kind)
    ctrl = DiskController()
    assert ctrl.open_disk(str(source))
    assert ctrl.disk.read_sector(0, 0, 1) == bytes(128)
    assert ctrl.disk.inspect_sector(1).data is None
    target = tmp_path / ("converted." + target_type.lower())
    target.write_bytes(b"keep me")
    with pytest.raises(OSError, match="LBA 1"):
        ctrl.export_disk(str(target), target_type)
    assert target.read_bytes() == b"keep me"
    assert ctrl.driver.file_path == str(source)
    copy = tmp_path / ("copy" + source.suffix)
    assert ctrl.export_disk(str(copy), ctrl.driver.driver_type)
    ctrl.close_disk()
    assert copy.read_bytes() == source.read_bytes() == original


def test_verification_rejects_missing_record_even_when_zero_filled_hash_matches(
    tmp_path, monkeypatch
):
    source, _ = _capture(tmp_path, "complete")
    _, omitted = _capture(tmp_path, "imd")
    ctrl = DiskController()
    assert ctrl.open_disk(str(source))

    def drop_last_record(controller, staged, *args):
        staged.write_bytes(omitted)
        verify_conversion(controller, staged, *args)

    monkeypatch.setattr("fatfloppy.core.controller.verify_conversion", drop_last_record)
    target = tmp_path / "unverified.imd"
    with pytest.raises(OSError, match="LBA 1"):
        ctrl.export_disk(str(target), "IMD")
    assert not target.exists()
    ctrl.close_disk()


@pytest.mark.parametrize("kind", ["complete", "suspect"])
def test_real_zeroes_and_captured_crc_errors_are_readable(tmp_path, kind):
    source, _ = _capture(tmp_path, kind)
    ctrl = DiskController()
    assert ctrl.open_disk(str(source))
    assert ("damaged" in ctrl.disk.sector_info(1).flags) == (kind == "suspect")
    target = tmp_path / "converted.img"
    assert ctrl.export_disk(str(target), "IMG")
    assert target.read_bytes() == b"A" * 128 + bytes(128)
    ctrl.close_disk()


@pytest.mark.parametrize("missing", [False, True])
def test_conversion_reads_uncached_physical_sectors(tmp_path, monkeypatch, missing):
    ctrl = DiskController()
    profile = ctrl.known_formats["ibm_3.5_720k"].physical_format
    geometry = replace(
        profile,
        cylinders=1,
        heads=1,
        track_formats=[replace(profile.track_formats[0], track_end=0, head_end=0)],
    )
    drive = MemoryDrive(monkeypatch, geometry)
    if missing:
        track = drive.make_track(0, 0)
        track.sectors.pop()
        drive.install(track)
    ctrl.driver = GreaseweazleDriver()
    ctrl.driver.read_only = True
    ctrl.disk = Disk(ctrl.driver)
    ctrl.set_geometry(geometry)
    target = tmp_path / "saved.img"
    if missing:
        with pytest.raises(OSError):
            ctrl.export_disk(str(target), "IMG")
        assert not target.exists()
    else:
        assert ctrl.export_disk(str(target), "IMG")
        assert target.read_bytes() == b"".join(bytes([n]) * 512 for n in range(1, 10))
    assert drive.reads[0, 0] and not drive.writes
    ctrl.close_disk()
