"""A matching image size and FM/MFM label do not imply a matching disk codec."""

from dataclasses import replace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.drivers.detectors.greaseweazle_detector import (
    GreaseweazleFormatDetector,
)
from fatfloppy.core.filesystem_registry import FilesystemRegistry

from .greaseweazle_media import MemoryDrive


@pytest.mark.parametrize(
    "name",
    [
        "hdos_5.25_100k",
        "cpm_5.25_100k",
        "cpm_8_mits_dsk_308k",
        "cpm_5.25_mits_mini_70k",
        "cpm_5.25_northstar_ssdd_1k",
        "altair_8_dos_basic",
        "cbm_1541_d64",
        "cbm_1581_d81",
        "dec_rainbow_400k",
        "apollo_1.2m_wbak",
        "rt11_rx02",
    ],
)
def test_image_geometry_cannot_authorize_a_physical_format(name):
    profile = FilesystemRegistry.get_all_formats()[name]
    driver = gw.GreaseweazleDriver(drive_size=profile.media_sizes[0])
    assert not gw.supports_physical_profile(profile)
    assert not driver.prepare_for_format_application({"format_name": name})[0]


def test_supported_physical_profiles_have_working_track_definitions():
    profiles = FilesystemRegistry.get_all_formats()
    supported = {k for k, p in profiles.items() if gw.supports_physical_profile(p)}
    assert {
        "ibm_3.5_720k",
        "ibm_5.25_360k",
        "ibm_8_250k",
        "cpm_8_ssdd_imsai_mixed",
        "cpm_8_sssd_250k",
        "hdos_5.25_200k_dssd",
        "hdos_8_1m_dsdd",
    } <= supported
    double = {
        k
        for k, p in profiles.items()
        if gw.supports_physical_profile(p, double_step=True)
    }
    assert "ibm_5.25_360k" in double and double <= supported
    assert all(profiles[k].physical_format.cylinders <= 40 for k in double)
    for name in supported:
        p = profiles[name]
        driver = gw.GreaseweazleDriver(drive_size=p.media_sizes[0])
        assert driver.prepare_for_format_application({"format_name": name})[0]
        driver.set_physical_format(p.physical_format)
        assert driver.using_custom_diskdef, name


@pytest.mark.parametrize(
    "name, cylinder, second_id, rotation",
    [
        ("cpm_8_sssd_250k_sequential", 0, 2, 1),
        ("cpm_8_sssd_250k_interleave4", 0, 5, 1),
        ("cpm_8_ssdd_imsai_mixed", 0, 7, 1),
        ("cpm_8_ssdd_imsai_mixed", 1, 10, 1),
        ("ibm_3.5_1.68m", 0, 2, 2),
        ("ibm_3.5_1.72m", 0, 2, 2),
    ],
)
def test_software_sector_id_is_independent_of_rotational_order(
    name, cylinder, second_id, rotation
):
    profile = FilesystemRegistry.get_all_formats()[name]
    driver = gw.GreaseweazleDriver(drive_size=profile.media_sizes[0])
    driver.set_physical_format(profile.physical_format)
    assert driver.describe_sector(cylinder, 0, 1).sector_id == second_id
    assert driver.fmt_cls.track_map[cylinder, 0].interleave == rotation


def test_software_skew_with_duplicate_ids_cannot_authorize_writes():
    pf = FilesystemRegistry.get_all_formats()["cpm_8_sssd_250k"].physical_format
    track = replace(pf.track_formats[0], sector_translation_table=[1] * 26)
    driver = gw.GreaseweazleDriver(drive_size="8")
    driver.set_physical_format(replace(pf, track_formats=[track]))
    assert not driver.using_custom_diskdef


def test_detector_ignores_image_only_profile_with_identical_sector_geometry(
    monkeypatch,
):
    profile = DiskController().known_formats["ibm_3.5_720k"]
    drive = MemoryDrive(monkeypatch, profile.physical_format)
    driver = gw.GreaseweazleDriver()
    image_profile = replace(profile, ibm_soft_sectored=False)
    detector = GreaseweazleFormatDetector(
        Disk(driver), driver, {image_profile.name: image_profile}
    )
    monkeypatch.setattr(
        detector, "_score", lambda *_: pytest.fail("image profile was probed")
    )
    assert detector.detect()[:2] == (None, None)
    assert driver.write_block_reason
    assert not drive.writes
