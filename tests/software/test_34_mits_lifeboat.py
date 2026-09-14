"""
MITS Altair 8" Lifeboat CP/M detection and complete directory listing.

Its split sector order is verified independently in test_74. Directory
plausibility alone previously accepted the wrong ordering, and a displaced
copyright banner in PIP.COM hid that corruption from this smoke test.
"""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from fatfloppy.core.controller import DiskController  # noqa: E402
from fatfloppy.core.filesystems.cpm_fs import CPMFilesystem  # noqa: E402

RES = Path(__file__).parent.parent / "resources" / "mits"

LIFEBOAT_FILES = {
    "ASM.COM",
    "CONFIG.COM",
    "COPY.COM",
    "DDT.COM",
    "DISKDEF.LIB",
    "DUMP.ASM",
    "DUMP.COM",
    "ED.COM",
    "FILECOPY.COM",
    "FORMAT.COM",
    "LOAD.COM",
    "MEMR.COM",
    "MEMR.DOC",
    "MOVCPM.COM",
    "PCGET.COM",
    "PCPUT.COM",
    "PIP.COM",
    "READ-ME.DOC",
    "SAVEUSER.COM",
    "SETCPM.COM",
    "STAT.COM",
    "SUBMIT.COM",
    "SYSGEN.COM",
    "USER.ASM",
    "XSUB.COM",
}


def test_lifeboat_mits_cpm_detects_and_reads():
    path = RES / "lifeboat_cpm22_8inch.dsk"
    if not path.exists():
        pytest.skip(f"resource missing: {path}")

    controller = DiskController()
    assert controller.open_disk(str(path), disk_type="MITS_DSK"), "failed to open"
    assert isinstance(controller.filesystem, CPMFilesystem), (
        f"not detected as CP/M (got {type(controller.filesystem).__name__})"
    )

    listing = {item["name"] for item in controller.list_directory("/")}
    assert listing == LIFEBOAT_FILES, (
        f"listing {sorted(listing)} != expected (wrong skew/DPB?)"
    )

    # Complete file hash from the original Lifeboat BIOS sector-order oracle.
    pip = controller.read_file("/PIP.COM")
    assert hashlib.sha256(pip).hexdigest() == (
        "6d8b2210786ec584979029678ae3d6bf87ee48f71ff0eb7c51eec7e0eb688787"
    )
    for name in listing:
        assert controller.read_file("/" + name) is not None, f"could not read {name}"
    controller.close_disk()
