"""Mixed-size metadata sectors must survive reads or fail conversion safely."""

import pytest

from fatfloppy.core.controller import DiskController

from .imd_fixtures import decode_imd, encode_imd, encode_td0


def _source(tmp_path, kind, sizes):
    payloads = [
        bytes((index * 67 + n) % 256 for n in range(size))
        for index, size in enumerate(sizes)
    ]
    raw = (
        encode_td0(payloads)
        if kind == "TD0"
        else encode_imd([{"cylinder": 0, "ids": [1, 2, 3], "payloads": payloads}])
    )
    source = tmp_path / ("source." + kind.lower())
    source.write_bytes(raw)
    return source, raw, payloads


@pytest.mark.parametrize("kind", ["IMD", "TD0"])
@pytest.mark.parametrize("sizes", [(128, 256, 512), (512, 256, 128), (128, 128, 128)])
def test_disk_reads_each_declared_size_without_padding_or_truncation(
    tmp_path, kind, sizes
):
    source, original, payloads = _source(tmp_path, kind, sizes)
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        assert [controller.disk.read_sector(0, 0, i) for i in range(3)] == payloads
        assert controller.disk.read_sectors(0, 0, 0, 3) == b"".join(payloads)
    finally:
        controller.close_disk()
    assert source.read_bytes() == original


@pytest.mark.parametrize("sizes", [(128, 256, 512), (512, 256, 128)])
def test_disk_writes_follow_each_recorded_sector_length(tmp_path, sizes):
    source, _original, payloads = _source(tmp_path, "IMD", sizes)
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        payloads[1] = b"X" * sizes[1]
        controller.disk.write_sector(0, 0, 1, payloads[1])
        controller.flush()
        assert decode_imd(source.read_bytes())[0]["payloads"] == payloads
        payloads = [bytes([i + 3]) * size for i, size in enumerate(sizes)]
        controller.disk.write_sectors(0, 0, 0, b"".join(payloads))
        controller.flush()
        assert decode_imd(source.read_bytes())[0]["payloads"] == payloads
        before = source.read_bytes()
        with pytest.raises(ValueError, match="size"):
            controller.disk.write_sector(0, 0, 1, bytes(sizes[1] + 1))
        assert not controller.driver.dirty
        assert source.read_bytes() == before
    finally:
        controller.close_disk()


@pytest.mark.parametrize(
    "source_kind,target_kind", [("TD0", "IMD"), ("TD0", "IMG"), ("IMD", "IMG")]
)
@pytest.mark.parametrize("sizes", [(128, 256, 512), (512, 256, 128)])
@pytest.mark.parametrize("existing", [False, True])
def test_unsupported_conversion_refuses_before_publishing(
    tmp_path, source_kind, target_kind, sizes, existing
):
    source, original, payloads = _source(tmp_path, source_kind, sizes)
    target = tmp_path / ("target." + target_kind.lower())
    if existing:
        target.write_bytes(b"precious existing destination")
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        driver, disk = controller.driver, controller.disk
        with pytest.raises(OSError):
            controller.export_disk(str(target), target_kind)
        assert controller.driver is driver and controller.disk is disk
        assert [driver.read_sector(0, 0, i) for i in range(3)] == payloads
        assert source.read_bytes() == original
        if existing:
            assert target.read_bytes() == b"precious existing destination"
        else:
            assert not target.exists()
        assert not list(tmp_path.glob(".fatfloppy-*"))
    finally:
        controller.close_disk()


def test_refused_export_retains_pending_source_edits(tmp_path):
    source, original, _payloads = _source(tmp_path, "IMD", (128, 256, 512))
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        controller.driver.write_sector(0, 0, 0, b"X" * 128)
        driver = controller.driver
        with pytest.raises(OSError):
            controller.export_disk(str(tmp_path / "target.img"), "IMG")
        assert controller.driver is driver and driver.dirty
        assert driver.read_sector(0, 0, 0) == b"X" * 128
        assert source.read_bytes() == original
    finally:
        controller.close_disk()


@pytest.mark.parametrize(
    "source_kind,target_kind", [("TD0", "IMD"), ("TD0", "IMG"), ("IMD", "IMG")]
)
def test_uniform_sector_conversion_preserves_payloads(
    tmp_path, source_kind, target_kind
):
    source, original, payloads = _source(tmp_path, source_kind, (128, 128, 128))
    target = tmp_path / ("target." + target_kind.lower())
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        assert controller.export_disk(str(target), target_kind)
    finally:
        controller.close_disk()
    assert source.read_bytes() == original
    if target_kind == "IMD":
        assert decode_imd(target.read_bytes())[0]["payloads"] == payloads
    else:
        assert target.read_bytes() == b"".join(payloads)


def test_mixed_sector_same_format_save_as_remains_exact(tmp_path):
    source, original, _payloads = _source(tmp_path, "IMD", (128, 256, 512))
    target = tmp_path / "copy.imd"
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        assert controller.export_disk(str(target), "IMD")
    finally:
        controller.close_disk()
    assert target.read_bytes() == source.read_bytes() == original


@pytest.mark.parametrize("physical_heads", [False, True])
def test_recorded_sizes_follow_the_same_head_mapping_as_io(tmp_path, physical_heads):
    source = tmp_path / "heads.imd"
    payloads = [b"A" * 128, b"B" * 256]
    source.write_bytes(
        encode_imd(
            [
                {"cylinder": 0, "head": head, "ids": [1], "payloads": [payload]}
                for head, payload in enumerate(payloads)
            ]
        )
    )
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        controller.disk.physical_format.heads_inverted = True
        controller.driver.uses_physical_heads = physical_heads
        ordered = payloads[::-1] if physical_heads else payloads
        assert controller.disk.read_sectors(0, 0, 0, 2) == b"".join(ordered)
        replacements = [bytes([i + 10]) * len(data) for i, data in enumerate(ordered)]
        controller.disk.write_sectors(0, 0, 0, b"".join(replacements))
        controller.flush()
        expected = replacements[::-1] if physical_heads else replacements
        assert [
            track["payloads"][0] for track in decode_imd(source.read_bytes())
        ] == expected
    finally:
        controller.close_disk()


@pytest.mark.parametrize("start", [0, 1, 10])
def test_export_exact_raw_positions_for_offset_ids(tmp_path, start):
    source = tmp_path / "ids.imd"
    payloads = [bytes([j]) * 128 for j in (3, 1, 2)]
    original = encode_imd(
        [{"cylinder": 0, "ids": [start + 2, start, start + 1], "payloads": payloads}]
    )
    source.write_bytes(original)
    c = DiskController()
    assert c.open_disk(str(source))
    target = tmp_path / "target.img"
    assert c.export_disk(str(target), "IMG")
    c.close_disk()
    assert target.read_bytes() == payloads[1] + payloads[2] + payloads[0]
    assert source.read_bytes() == original


def test_sparse_ids_cannot_overwrite_next_track_or_destination(tmp_path):
    source = tmp_path / "hole.imd"
    original = encode_imd(
        [
            {"cylinder": i, "ids": ids, "payloads": [bytes([n]) * 128 for n in ids]}
            for i, ids in enumerate(([1, 3], [1, 2]))
        ]
    )
    source.write_bytes(original)
    target = tmp_path / "target.img"
    target.write_bytes(b"keep")
    c = DiskController()
    assert c.open_disk(str(source))
    with pytest.raises(OSError, match="sector IDs"):
        c.export_disk(str(target), "IMG")
    assert target.read_bytes() == b"keep"
    assert source.read_bytes() == original
    c.close_disk()
