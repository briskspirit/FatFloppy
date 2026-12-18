"""Optional real-flux replay. Set FATFLOPPY_H17_SCP to a directory with both
unpacked Siemens FDD100-5 captures from https://github.com/keirf/greaseweazle/issues/582.
"""

import os
from pathlib import Path

import pytest
from greaseweazle.image.scp import SCP

from fatfloppy.core.h17_drive import decode_track
from fatfloppy.core.hard_sectors import identify_hard_sectors


@pytest.mark.skipif(
    not os.environ.get("FATFLOPPY_H17_SCP"), reason="External H17 flux captures"
)
@pytest.mark.parametrize("raw", [True, False])
def test_read_h17_scp(raw):
    path = Path(os.environ["FATFLOPPY_H17_SCP"]) / (
        "test_hard.scp" if raw else "test_hard_no_raw.scp"
    )
    scp = SCP.from_file(str(path), None, {})
    data = bytearray()
    orders = set()
    for cylinder in range(40):
        flux = scp.get_track(cylinder, 0)
        if raw:
            assert identify_hard_sectors(flux, False, "H17") == 300
        else:
            # This SCP has only grouped revolutions. Approximate slot
            # boundaries for offline replay only. Hardware requires all holes.
            flux.sector_list = [[ticks / 10] * 10 for ticks in flux.index_list]
        track = decode_track(flux, cylinder)
        assert track.volumes == bytes(10)
        orders.add(track.order)
        data.extend(track.data)
    assert len(orders) > 1
    assert (
        data
        == (Path(__file__).parents[1] / "resources/HDOS/HDOS_2-0_TEST.h8d").read_bytes()
    )
