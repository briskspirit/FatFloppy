"""Check the installed app's plugin inventory and real image reads before release."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from fatfloppy import __version__
from fatfloppy.bundle_check import inventory

RESOURCES = Path(__file__).resolve().parents[1] / "tests/resources"

# Each image exercises automatic driver detection and a known file read.
# Apollo hashes are from independent reference dumps (tests 51 and 54). The
# Z-100 hash was derived directly from expanded IMD blocks (test_cpm_dpb_safety).
SAMPLES = {
    "populated_read_test_360k.img": (
        "/TEST.TXT",
        "IMG",
        "FAT12",
        "8a25b8c19d878ffd469159fbdd460d39426178e5081fa2f631103db758a693f3",
    ),
    "HDOS/HDOS_2-0_TEST.h17disk": (
        "/BOOT.ABS",
        "H17",
        "HDOS",
        "b1b2797e5b20686a275a9afd6d2700f772f5640468aa3698c685cfcf21c47b53",
    ),
    "APOLLO/disk8.img": (
        "/install/com/cleanup_v1.0",
        "APOLLO",
        "APOLLO_WBAK",
        "3e4f699d17b9b08936e1f1d501bec3c3a56c4d2e978eb64134a32ac4186539e1",
    ),
    "APOLLO/disk5.img": (
        "/SYS/SPM/STARTUP_TEMPLATES/STARTUP.SPM",
        "APOLLO",
        "APOLLO_AEGIS",
        "e978b375bc37f872936ffad482c40c539b8588cf5f5f3f9d5bcc5c5316ea3f03",
    ),
    "CBM/1581_demo.d81": (
        "/HOW TO USE",
        "CBM",
        "CBMDOS",
        "634459a203a39dcc0cc15675342417726697c6138688b58160f6d7136eea1d1b",
    ),
    "RT11/BA-P732B-BC.DSK": (
        "/SWAP.SYS",
        "IMG",
        "RT11",
        "e57887d05051817eff3b9e8ae1df2e0727c8d96fb2e4795dba313cf08581921a",
    ),
    "TD0/cpm22dri.td0": (
        "/MOVCPM.COM",
        "TD0",
        "CPM",
        "e5d6f72490db0f1aa5ca4826fc6d0644604eae71ed8df4e611233d8c3e3ac401",
    ),
    # Synthetic single-density North Star DOS image with one text sector.
    "northstar/synthetic_horizon.nsi": (
        "/HELLO",
        "IMG",
        "NSDOS",
        "88429abba3c115072934e6847db23dfa2bca1eae0094dec39f894ad7779bfa83",
    ),
    # Synthetic data-only Mini-Disk with a sequential BASIC source file.
    "mits/synthetic_altair_mini.dsk": (
        "/HELLO",
        "MITS_DSK",
        "ALTAIR",
        "f453aa85e4f3b155f42cb8f5cda857e0cbf92f45cf7ec7a1582a817400c07ced",
    ),
    "mits/cpm22at11_mini_5inch.dsk": (
        "/AFORMAT.COM",
        "MITS_DSK",
        "CPM",
        "6ef5634acfeeaf35e8409da46ccaacc2c67ee5c5a74c116109f3965410323490",
    ),
    "cpm_extra/cpm85_z100.imd": (
        "/FORMAT.ASM",
        "IMD",
        "CPM",
        "827b974c5a1dbf86ad9e15161292d36a2dcf1c4f8d7e5545d0d3ab8058f67d72",
    ),
}


def prepare(directory: Path) -> dict:
    requests = {}
    expected = {}
    for relative, (member, *result) in SAMPLES.items():
        image = Path(
            shutil.copyfile(RESOURCES / relative, directory / Path(relative).name)
        )
        requests[image.name] = member
        expected[image.name] = result
    (directory / "samples.json").write_text(json.dumps(requests), encoding="utf-8")
    return {
        "version": __version__,
        "inventory": inventory(),
        "samples": expected,
        "frozen": True,
    }


def verify(executable: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        expected = prepare(directory)
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        completed = subprocess.run(
            [str(executable.resolve()), "--check-bundle", str(directory)],
            cwd=directory,
            env=env,
            timeout=90,
            check=False,
        )
        report = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        if "error" in report:
            raise RuntimeError(report["error"])
        completed.check_returncode()
        for key, value in expected.items():
            if report.get(key) != value:
                raise RuntimeError(
                    f"Bundle {key} mismatch. Expected {value}, got {report.get(key)}"
                )
        print(
            f"FatFloppy {__version__} frozen plugin check passed for {len(SAMPLES)} reference images."
        )


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
