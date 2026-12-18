"""Identify the stock Altair CP/M 2.2 layouts in the reserved BIOS tracks."""

from dataclasses import replace

# Lifeboat BIOS.ASM (mitsDrv, xlate), 2.2AT ABIOS.ASM and Mini BIOS.ASM
# (disk parameter blocks and skew tables). DPB words are little endian.
# See https://deramp.com/downloads/altair/software/8_inch_floppy/CPM/CPM%202.2/
# and https://deramp.com/downloads/altair/software/minidisk/CPM%202.2/
_LIFE = bytes.fromhex("20 00 04 0f 00 95 00 3f 00 80 00 10 00 02 00")
_AT = bytes.fromhex("20 00 04 0f 00 95 00 3f 00 c0 00 10 00 02 00")
_MINI = bytes.fromhex("10 00 03 07 00 3d 00 1f 00 80 00 08 00 04 00")
_MINI_XLAT = bytes([*range(1, 17, 2), *range(2, 17, 2)])


def bios_mits_config(disk, profile):
    """Use only a complete matching DPB and translation table, never a user file."""
    from .filesystems.formats.cpm_formats import MITS_SYSTEM_SECTOR_TRANSLATION

    if profile.name not in (
        "cpm_8_mits_altair_308k_mits_split",
        "cpm_5.25_mits_mini_70k",
    ):
        return None
    dpb = profile.filesystem_config
    # On 8" disks tracks 2 through 5 still have boot-style frames, but
    # contain the user directory and files. Only the first two are reserved.
    system = bytearray()
    for t in range(dpb.off):
        slots = {}
        for index in range(dpb.spt):
            sector = disk.inspect_sector(t * dpb.spt + index)
            if (
                sector.info.flags - {"compressed"}
                or not sector.data
                or len(sector.data) != 128
            ):
                return None
            slots[sector.info.sector_id] = sector.data
        if sorted(slots) != list(range(1, dpb.spt + 1)):
            return None
        for slot in sorted(slots):
            system.extend(slots[slot])
    if dpb.spt == 16:
        if _MINI + _MINI_XLAT in system:
            return replace(dpb, al0=0x80, cks=8, _bios_reserved_blocks=1)
        return None
    xlat = bytes(MITS_SYSTEM_SECTOR_TRANSLATION)
    # Lifeboat has 62 bytes of BIOS code between the end of the DPB
    # and the start of XLATE. 2.2AT stores them consecutively.
    start = system.find(_LIFE)
    lifeboat = start >= 0 and system.startswith(xlat, start + 77)
    at = _AT + xlat in system
    if lifeboat == at:
        return None
    return replace(
        dpb,
        dsm=149,
        al0=0x80 if lifeboat else 0xC0,
        cks=16,
        _bios_reserved_blocks=2 if at else 1,
    )
