"""Custom IDs survive dialog parameters, image serialization and fresh opens."""

import copy
import os
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

from fatfloppy.core.controller import DiskController
from fatfloppy.core.format_detection import MetadataBasedDetector
from fatfloppy.gui.dialogs import CreateImageDialog, DriveSelectionDialog


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


def imd_tracks(path):
    """Independent minimal parser for the normal/compressed generated records."""
    raw = path.read_bytes()
    position = raw.index(b"\x1a") + 1
    result = {}
    while position < len(raw):
        mode, cylinder, head, count, size_code = raw[position : position + 5]
        assert mode <= 5 and head in (0, 1) and size_code <= 6
        position += 5
        ids = list(raw[position : position + count])
        position += count
        sectors = {}
        for sector_id in ids:
            record_type = raw[position]
            position += 1
            size = 128 << size_code
            assert record_type in (1, 2)
            if record_type == 1:
                sectors[sector_id] = raw[position : position + size]
                position += size
            else:
                sectors[sector_id] = raw[position : position + 1] * size
                position += 1
        result[cylinder, head] = (ids, sectors)
    assert position == len(raw)
    return result


@pytest.mark.parametrize("start", [0, 1, 10, 248])
@pytest.mark.parametrize("with_base", [False, True])
def test_custom_ids_are_serialized_and_reopen(tmp_path, start, with_base):
    c = DiskController()
    params = {
        "filesystem_type": "FAT12",
        "cylinders": 40,
        "heads": 1,
        "sectors_per_track": 8,
        "bytes_per_sector": 512,
        "encoding": "MFM",
        "rate": 250,
        "id_start": start,
    }
    if with_base:
        params["base_profile_name"] = "ibm_5.25_160k"
    profile = c.create_custom_profile(params)
    assert profile is not None
    c.known_formats[profile.name] = profile
    path = tmp_path / "custom.imd"
    try:
        assert c.format_disk_media(profile.name, file_path=str(path), disk_type="IMD")
        payload = bytes(range(251)) * 7
        assert c.write_file("/FIRST.BIN", payload)
        c.flush()
    finally:
        c.close_disk()
    tracks = imd_tracks(path)
    assert len(tracks) == 40
    assert all(ids == list(range(start, start + 8)) for ids, _ in tracks.values())
    reopened = DiskController()
    try:
        assert reopened.open_disk(str(path))
        assert reopened.read_file("/FIRST.BIN") == payload
        assert reopened.write_file("/SECOND.TXT", b"second file")
        reopened.flush()
    finally:
        reopened.close_disk()
    final = DiskController()
    try:
        assert final.open_disk(str(path))
        assert final.read_file("/FIRST.BIN") == payload
        assert final.read_file("/SECOND.TXT") == b"second file"
    finally:
        final.close_disk()
    assert all(
        ids == list(range(start, start + 8)) for ids, _ in imd_tracks(path).values()
    )


@pytest.mark.parametrize("start", [0, 10])
def test_auto_open_retains_ids_from_independently_encoded_imd(tmp_path, start):
    raw_path = tmp_path / "source.img"
    creator = DiskController()
    try:
        assert creator.format_disk_media(
            "ibm_5.25_160k", file_path=str(raw_path), disk_type="IMG"
        )
        assert creator.write_file("/KEEP.BIN", bytes(range(256)) * 4)
        creator.flush()
    finally:
        creator.close_disk()
    source = raw_path.read_bytes()
    data = bytearray(b"IMD 1.18: custom ID oracle\x1a")
    for cylinder in range(40):
        data += bytes([5, cylinder, 0, 8, 2]) + bytes(range(start, start + 8))
        for sector in range(8):
            offset = (cylinder * 8 + sector) * 512
            data += b"\x01" + source[offset : offset + 512]
    path = tmp_path / "oracle.imd"
    path.write_bytes(data)
    c = DiskController()
    try:
        assert c.open_disk(str(path))
        assert c.read_file("/KEEP.BIN") == bytes(range(256)) * 4
        assert c.write_file("/NEW.TXT", b"freshly written")
        c.flush()
    finally:
        c.close_disk()
    # Reconstruct the raw sectors using the declared IDs, independent of the reader.
    tracks = imd_tracks(path)
    raw_path.write_bytes(
        b"".join(
            tracks[cylinder, 0][1][sector_id]
            for cylinder in range(40)
            for sector_id in range(start, start + 8)
        )
    )
    check = DiskController()
    try:
        assert check.open_disk(str(raw_path))
        assert check.read_file("/KEEP.BIN") == bytes(range(256)) * 4
        assert check.read_file("/NEW.TXT") == b"freshly written"
    finally:
        check.close_disk()


@pytest.mark.parametrize("start", [0, 1, 10])
def test_physical_dialog_custom_ids_reach_shared_builder(app, monkeypatch, start):
    del app
    # The dialog's device-presence check is the only hardware entry point.
    monkeypatch.setattr(
        "fatfloppy.core.drivers.greaseweazle.open_board",
        lambda *_: (_ for _ in ()).throw(OSError("simulated no USB")),
    )
    dialog = DriveSelectionDialog()
    dialog.format_combo.setCurrentIndex(dialog.format_combo.findData("custom"))
    dialog.format_widgets["sectors_spin"].setValue(8)
    dialog.format_widgets["id_start_spin"].setValue(start)
    params = dialog.get_selection()[2]
    assert params["id_start"] == start
    pf = DiskController()._create_physical_format(params)
    assert all(
        tf.id_start == start
        and tf.sector_translation_table == list(range(start, start + 8))
        for tf in pf.track_formats
    )
    dialog.close()


def test_image_dialog_custom_id_reaches_profile(app, tmp_path):
    del app
    dialog = CreateImageDialog()
    dialog.format_combo.setCurrentIndex(dialog.format_combo.findData("ibm_3.5_720k"))
    dialog.advanced_checkbox.setChecked(True)
    dialog.directory_input.setText(str(tmp_path))
    dialog.file_name_input.setText("custom.imd")
    dialog.format_widgets["id_start_spin"].setValue(10)
    profile = DiskController().create_custom_profile(dialog.get_selection()[1])
    assert profile.physical_format.track_formats[0].id_start == 10
    assert profile.physical_format.track_formats[0].sector_translation_table == list(
        range(10, 19)
    )
    dialog.close()


@pytest.mark.parametrize(
    "start,count", [(-1, 8), (249, 8), (256, 1), (-1, 9), (248, 9)]
)
@pytest.mark.parametrize("with_base", [False, True])
def test_ids_outside_serializable_byte_range_are_rejected(start, count, with_base):
    c = DiskController()
    params = {"filesystem_type": "FAT12", "id_start": start, "sectors_per_track": count}
    base = c.known_formats["ibm_3.5_720k"] if with_base else None
    if with_base:
        params["base_profile_name"] = base.name
    with pytest.raises(ValueError, match="[Ss]ector.*ID|ID.*[Ss]ector"):
        c._create_physical_format(params, base)
    assert c.create_custom_profile(params) is None


def test_explicit_translation_is_preserved_or_rebuilt_only_on_id_change():
    c = DiskController()
    base = copy.deepcopy(c.known_formats["dec_rainbow_400k"])
    expected = [1, 3, 5, 7, 9, 2, 4, 6, 8, 10]
    assert (
        c._create_physical_format({"id_start": 1}, base)
        .track_formats[0]
        .sector_translation_table
        == expected
    )
    shifted = c._create_physical_format({"id_start": 10}, base)
    assert shifted.track_formats[0].sector_translation_table == [
        10,
        12,
        14,
        16,
        18,
        11,
        13,
        15,
        17,
        19,
    ]
    assert base.physical_format.track_formats[0].sector_translation_table == expected


def test_metadata_matching_requires_same_head_regions_but_allows_id_reordering():
    base = copy.deepcopy(DiskController().known_formats["ibm_3.5_720k"])
    tf = base.physical_format.track_formats[0]
    base.physical_format.track_formats = [
        replace(tf, head_start=0, head_end=0, rate=250),
        replace(tf, head_start=1, head_end=1, rate=500),
    ]
    detector = MetadataBasedDetector(None, None, {base.name: base})
    detected = copy.deepcopy(base.physical_format)
    for track in detected.track_formats:
        track.sector_translation_table.reverse()
    assert (
        detector._match_to_known_profile(detected, base.filesystem_config) == base.name
    )
    detected.track_formats[0].head_start = detected.track_formats[0].head_end = 1
    detected.track_formats[1].head_start = detected.track_formats[1].head_end = 0
    assert detector._match_to_known_profile(detected, base.filesystem_config) is None
