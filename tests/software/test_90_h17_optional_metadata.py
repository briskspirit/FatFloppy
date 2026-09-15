"""F31: logical H8DB data works even when optional SecM is absent."""

import pytest

from fatfloppy.core.drivers.h17 import H17ImageDriver

from .h17_fixtures import block, blocks, make_v2, read_all


@pytest.mark.parametrize("tracks,sides", [(40, 1), (40, 2), (80, 2)])
def test_optional_metadata_absence_preserves_reads_and_persists_writes(
    tmp_path, tracks, sides
):
    image, payload = make_v2(tracks, sides, metadata=False)
    path = tmp_path / "no-metadata.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    all_sectors_match = read_all(driver, tracks, sides) == payload
    assert all_sectors_match
    replacement = b"last sector".ljust(256, b".")
    driver.write_sector(tracks - 1, sides - 1, 9, replacement)
    driver.flush()
    expected = payload[:-256] + replacement
    after = path.read_bytes()
    assert blocks(after)[b"H8DB"][1] == expected
    assert b"SecM" not in blocks(after)
    assert blocks(after)[b"Xtra"] == blocks(image)[b"Xtra"]
    assert read_all(H17ImageDriver(str(path)), tracks, sides) == expected


def test_failed_optional_metadata_save_retains_pending_write(tmp_path, monkeypatch):
    image, payload = make_v2(metadata=False)
    path = tmp_path / "failed-save.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    replacement = b"pending".ljust(256, b"!")
    driver.write_sector(0, 0, 1, replacement)
    from fatfloppy.core.drivers import h17

    real_write = h17.atomic_write
    with monkeypatch.context() as patch:
        patch.setattr(
            h17, "atomic_write", lambda *_args: (_ for _ in ()).throw(OSError("failed"))
        )
        with pytest.raises(OSError):
            driver.flush()
    assert path.read_bytes() == image
    assert driver.dirty
    assert driver.read_sector(0, 0, 1) == replacement
    monkeypatch.setattr(h17, "atomic_write", real_write)
    driver.flush()
    saved_data_matches = (
        blocks(path.read_bytes())[b"H8DB"][1]
        == payload[:256] + replacement + payload[512:]
    )
    assert saved_data_matches


@pytest.mark.parametrize(
    "damage", ["missing_h8db", "truncated_h8db", "empty_secm", "partial_secm"]
)
def test_damaged_image_is_not_mistaken_for_optional_metadata_absence(tmp_path, damage):
    image, _ = make_v2(metadata=False)
    if damage == "missing_h8db":
        image = image[:248]
    elif damage == "truncated_h8db":
        image = image[: 256 + 400 * 256 - 1]
    elif damage == "empty_secm":
        image += block(b"SecM", b"")
    else:
        with_metadata, _ = make_v2()
        image += block(b"SecM", blocks(with_metadata)[b"SecM"][1][:16])
    path = tmp_path / "damaged.h17disk"
    path.write_bytes(image)
    with pytest.raises(ValueError, match="H8DB|SecM"):
        H17ImageDriver(str(path))
    assert path.read_bytes() == image


@pytest.mark.parametrize("address", [(40, 0, 0), (0, 1, 0), (0, 0, 10), (-1, 0, 0)])
def test_missing_sector_write_is_rejected_before_dirtying(tmp_path, address):
    image, _ = make_v2(metadata=False)
    path = tmp_path / "invalid-address.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    with pytest.raises(ValueError, match="[Ss]ector|[Mm]etadata"):
        driver.write_sector(*address, bytes(256))
    assert not driver.dirty
    assert path.read_bytes() == image


def test_flush_cannot_acknowledge_a_write_with_missing_address(tmp_path):
    image, _ = make_v2()
    path = tmp_path / "lost-address.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    driver.write_sector(0, 0, 1, b"pending".ljust(256, b"!"))
    del driver.sector_metadata[(0, 0, 1)]
    with pytest.raises(OSError, match="metadata|location"):
        driver.flush()
    assert driver.dirty
    assert (0, 0, 1) in driver.modified_sectors
    assert path.read_bytes() == image


def test_inferred_addresses_do_not_claim_recorded_header_metadata(tmp_path):
    image, _ = make_v2(metadata=False)
    path = tmp_path / "no-recorded-headers.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    assert driver.get_sector_status(0, 0, 0) is None
    assert driver.get_sector_volume(0, 0, 0) is None
    assert driver.get_track_volumes(0, 0) == []
