"""Image output choices reflect actual target layout limits."""

import pytest

from fatfloppy.core.driver_factory import DriverFactory
from fatfloppy.core.filesystem_registry import FilesystemRegistry


@pytest.mark.parametrize(
    "profile, drivers",
    [
        ("ibm_3.5_1.44m", {"IMG", "IMD"}),
        ("ibm_3.5_2.88m", {"IMG"}),
        ("rt11_logical_988", {"IMG"}),
        ("cbm_1541_d64", {"CBM", "IMG"}),
        ("cbm_1571_d71", {"CBM", "IMG"}),
        ("cbm_1581_d81", {"CBM", "IMG", "IMD"}),
        ("hdos_5.25_100k", {"H17", "IMG", "IMD"}),
        ("hdos_8_1m_dsdd", {"IMG", "IMD"}),
        ("cpm_5.25_mits_mini_70k", {"MITS_DSK", "IMG", "IMD"}),
        ("cpm_8_mits_dsk_308k", {"MITS_DSK", "IMG", "IMD"}),
    ],
)
def test_which_containers_can_encode_a_profile(profile, drivers):
    geometry = FilesystemRegistry.get_all_formats()[profile].physical_format
    options = DriverFactory.image_outputs(geometry)
    assert set(options) == drivers
    assert (".h8d" in options["IMG"][1]) == ("H17" in options)
    if "CBM" in drivers:
        assert options["CBM"][1] == ["." + profile.split("_")[-1]]


@pytest.mark.parametrize("name", ["TD0", "APOLLO"])
def test_read_only_archives_are_available_for_same_format_copies_only(name):
    geometry = FilesystemRegistry.get_all_formats()["ibm_3.5_720k"].physical_format
    assert name not in DriverFactory.image_outputs(geometry)
    options = DriverFactory.image_outputs(geometry, copy_type=name)
    assert set(options) == {"IMG", "IMD", name}
