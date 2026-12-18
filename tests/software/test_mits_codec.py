"""MITS D7 synchronization and disagreements between complete revolutions."""

from pathlib import Path

import pytest

from fatfloppy.core.mits_drive import MITSDrive

RESOURCES = Path(__file__).parents[1] / "resources/mits"


@pytest.mark.parametrize(
    "fmt,filename,slot_width,first",
    [
        ("mits.8", "lifeboat_cpm22_8inch.dsk", 2604, 224),
        ("mits.mini", "cpm22at11_mini_5inch.dsk", 3126, 288),
    ],
)
def test_d7_sync_and_two_turns(fmt, filename, slot_width, first):
    d = MITSDrive(None, fmt, False)
    data = (RESOURCES / filename).read_bytes()[: d.track_bytes]
    master, _ = d._make_master(0, 0, data)
    assert master.hardsector_bits == [slot_width] * d.sectors
    assert master.bits[::2].all()
    for i in range(d.sectors):
        slot = master.bits[i * slot_width : (i + 1) * slot_width]
        assert slot[1::2].find(1) == first // 2
        assert (
            slot[first + 1 : first + 137 * 16 : 2].tobytes()
            == data[i * 137 : (i + 1) * 137]
        )
        assert not slot[first + 137 * 16 + 1 :: 2].any()
    assert d._decode(0, master.flux(revs=2), True) == data
    with pytest.raises(OSError, match="second"):
        d._decode(0, master.flux(revs=1), False)
    with pytest.raises(ValueError, match="D7"):
        d._make_master(0, 0, b"\x00" + data[1:])
    with pytest.raises(ValueError):
        d._make_master(0, 0, data[:-1])
    # Change a single data bit in the final byte, outside the system
    # checksum and only on the second turn. The clocks are intact.
    one = master.flux(revs=1)
    master.bits[first + 137 * 16 - 1] ^= 1
    other = master.flux(revs=1)
    # Join at the index, carrying the trailing gap into the next turn.
    other.list[0] += one.index_list[0] - sum(one.list)
    one.list.extend(other.list)
    one.index_list.extend(other.index_list)
    one.sector_list.extend(other.sector_list)
    with pytest.raises(
        OSError, match="Conflicting Altair revolutions on track 0, slot 0"
    ):
        d._decode(0, one, False)
