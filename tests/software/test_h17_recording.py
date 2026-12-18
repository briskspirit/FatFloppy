"""H17Disk stores data by ID, with its header table in physical order."""

from dataclasses import replace
from pathlib import Path

import pytest

from fatfloppy.core.drivers.h17 import H17ImageDriver
from fatfloppy.core.h17_recording import H17_FORMATS, H17Recording, h17_geometry

RESOURCES = Path(__file__).parents[1] / "resources"


@pytest.mark.parametrize("name", H17_FORMATS)
def test_captured_headers_preserve_rotational_order(tmp_path, name):
    pf = h17_geometry(name)
    count = pf.total_sectors
    ids = bytes([4, 8, 0, 3, 9, 2, 7, 1, 6, 5])
    capture = H17Recording(
        name,
        bytes(i % 251 for i in range(count * 256)),
        bytes(i % 256 for i in range(count)),
        ids * (count // 10),
        bytes(i // 10 // pf.heads for i in range(count)),
    )
    path = tmp_path / "disk.h17disk"
    capture.save(path)
    driver = H17ImageDriver(str(path))
    assert driver.has_recorded_headers and driver.h8d_block_offset == 256
    assert path.read_bytes()[256 : 256 + len(capture.data)] == capture.data
    assert H17Recording.from_driver(driver) == capture
    assert driver.read_sector(0, 0, 8) == capture.data[2048:2304]
    with pytest.raises(ValueError):
        replace(capture, order=bytes(count))
    with pytest.raises(ValueError):
        replace(capture, tracks=bytes(count))


@pytest.mark.parametrize(
    "path", sorted(RESOURCES.rglob("*.h17disk")), ids=lambda p: p.name
)
def test_validate_original_checksums_before_recording(path, tmp_path):
    d = H17ImageDriver(str(path))
    capture = H17Recording.from_driver(d)
    target = tmp_path / "capture.h17"
    capture.save(target)
    assert H17Recording.from_driver(H17ImageDriver(str(target))) == capture
    # No padding or trusting status alone. Simulate damage after imaging.
    meta = d.sector_metadata[1, 0, 2]
    d.file_data[meta.offset_to_data] ^= 1
    with pytest.raises(ValueError, match="checksum"):
        H17Recording.from_driver(d)
    d.file_data[meta.offset_to_data] ^= 1
    meta.header_checksum ^= 1
    with pytest.raises(ValueError, match="checksum"):
        H17Recording.from_driver(d)


@pytest.mark.parametrize(
    "source", sorted(RESOURCES.rglob("*.h17disk")), ids=lambda p: p.name
)
def test_freeze_original_and_raw_h17_sources(tmp_path, source):
    from fatfloppy.core.controller import DiskController
    from fatfloppy.core.h17_recording import h17_image_format, h17_image_recording

    controller = DiskController()
    assert controller.open_disk(str(source))
    original = H17Recording.from_driver(controller.driver)
    assert h17_image_recording(controller) == original
    raw = tmp_path / "source.h8d"
    raw.write_bytes(original.data)
    assert controller.open_disk(str(raw))
    assert h17_image_format(controller) == original.format
    regenerated = h17_image_recording(controller)
    assert regenerated.data == original.data
    assert regenerated.tracks == original.tracks
    assert regenerated.order == bytes(range(10)) * 40
    assert regenerated.volumes == original.volumes
    controller.driver.image_data[:7680] = bytes(7680)
    assert h17_image_format(controller) is None
    with pytest.raises(ValueError):
        h17_image_recording(controller)


@pytest.mark.parametrize("sides,tracks", [(2, 40), (2, 80)])
def test_hdos_uses_even_and_odd_track_headers(tmp_path, sides, tracks):
    path = tmp_path / "double.h17disk"
    d = H17ImageDriver(str(path))
    d.format_h17(tracks=tracks, sides=sides, scheme="hdos", hdos_volume=27)
    d.flush()
    capture = H17Recording.from_driver(H17ImageDriver(str(path)))
    assert capture.tracks == bytes(i // 10 for i in range(sides * tracks * 10))
    assert capture.volumes == bytes(10) + bytes([27]) * (sides * tracks * 10 - 10)
    copy = tmp_path / "copy.h17disk"
    capture.save(copy)
    assert H17Recording.from_driver(H17ImageDriver(str(copy))) == capture
    with pytest.raises(ValueError, match="track number"):
        replace(
            capture, tracks=capture.tracks[:20] + bytes([1]) * 10 + capture.tracks[30:]
        )
