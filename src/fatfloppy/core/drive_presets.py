"""Selectable mechanical timings. These never select a recording or drive pin."""

from typing import Optional

from .drive_settings import DriveSettings

# Values are select (µs), step (µs), additional settling (ms) and spin-up
# (ms). The last step interval also elapses before the settle timer. See the
# drive timing section of the README for each source and any safety margins.
_COMMON = {
    "Board defaults": DriveSettings(),
    "Belt drive": DriveSettings(50000, 25000, 15, 1000),
}
_BY_SIZE = {
    "3.5": {
        # Sony specification correction sheet, Figs. 3-4, 3-6 and 3-7.
        "Sony MP-F53W": DriveSettings(
            10, 6000, 15, 1000, min_pre_write_us=100, min_post_write_us=925
        ),
        # FD-35HFN-22 §§8.3.4–7. Strictly more than 3 ms per step,
        # 100 µs from side switch to write and 650 µs from write to
        # side switch. Allow the additional time to READY at startup.
        "TEAC FD-35HFN-22": DriveSettings(
            10, 4000, 15, 900, min_pre_write_us=150, min_post_write_us=700
        ),
    },
    "5.25": {
        "Shugart SA400": DriveSettings(50000, 40000, 15, 1000),
        # TM100 Fig. 3-2. Provide spin-up margin over the 250 ms limit.
        "Tandon TM100-1 / -2": DriveSettings(
            1000, 5000, 15, 500, min_post_write_us=1000
        ),
        # JU-475-2 Fig. 5-6, including the longer MINI-mode erase tail.
        "Panasonic JU-475-2": DriveSettings(
            1000, 3000, 15, 500, min_pre_write_us=100, min_post_write_us=1100
        ),
        # FD-55 Fig. 212. Allow for the optional load solenoid and READY.
        "TEAC FD-55A / B": DriveSettings(
            35000, 6000, 15, 800, min_pre_write_us=100, min_post_write_us=1000
        ),
        "TEAC FD-55E / F / G": DriveSettings(
            35000, 3000, 15, 800, min_pre_write_us=100, min_post_write_us=1000
        ),
    },
    "8": {
        # SA800/801 general control timing specifies 18 ms after the last
        # step, longer than the 16 ms in the read-only timing figure.
        "Shugart SA800 / SA801": DriveSettings(35000, 8000, 10, 2000),
        "Shugart SA850 / SA851": DriveSettings(
            50000, 3000, 15, 2000, min_pre_write_us=100
        ),
    },
}


def timing_presets(
    drive_size: str, mits_format: Optional[str] = None
) -> dict[str, DriveSettings]:
    """Show only models for the selected drive size and any Altair mechanism."""
    values = {**_COMMON, **_BY_SIZE[drive_size]}
    if drive_size == "5.25" and mits_format == "mits.mini":
        values["Altair 88-MDS"] = DriveSettings(50000, 45000, 5, 1000)
    if drive_size == "8" and mits_format == "mits.8":
        values["Pertec FD400"] = DriveSettings(50000, 10000, 20, 5000)
    return values
