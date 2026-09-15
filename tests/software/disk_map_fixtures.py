"""Independent FAT ownership oracle and inspection of rendered Qt sectors."""

import re
import struct

from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import QGraphicsPolygonItem


def rendered_sectors(view, controller, head=0, units=None, path=None):
    view.draw_disk_map(
        controller, head, None, 0, 0, QFont(), QColor("black"), units, path
    )
    result = {}
    for item in view.scene.items():
        if not isinstance(item, QGraphicsPolygonItem) or not item.toolTip():
            continue
        tooltip = item.toolTip()
        match = re.match(r"LBA: (\d+)\nC:(\d+) H:(\d+) PhysSec:(\d+)", tooltip)
        assert match, tooltip
        lba, cylinder, side, sector_id = map(int, match.groups())
        key = cylinder, side, sector_id
        assert key not in result
        result[key] = (lba, item.brush().color().name(), tooltip)
    return result


def fat_oracle(raw):
    """Decode raw BPB, root directory and FAT12 chains without production helpers."""
    bps = struct.unpack_from("<H", raw, 11)[0]
    spc = raw[13]
    reserved = struct.unpack_from("<H", raw, 14)[0]
    fat_count = raw[16]
    roots = struct.unpack_from("<H", raw, 17)[0]
    spf = struct.unpack_from("<H", raw, 22)[0]
    root_lba = reserved + fat_count * spf
    data_lba = root_lba + (roots * 32 + bps - 1) // bps
    fat = raw[reserved * bps : (reserved + spf) * bps]
    files = {}
    for offset in range(root_lba * bps, root_lba * bps + roots * 32, 32):
        entry = raw[offset : offset + 32]
        if entry[0] == 0:
            break
        if entry[0] == 0xE5 or entry[11] & 0x18:
            continue
        name = entry[:8].decode().rstrip() + "." + entry[8:11].decode().rstrip()
        size = struct.unpack_from("<I", entry, 28)[0]
        cluster = struct.unpack_from("<H", entry, 26)[0]
        clusters = []
        while 2 <= cluster < 0xFF8:
            assert cluster not in clusters
            clusters.append(cluster)
            index = cluster * 3 // 2
            word = int.from_bytes(fat[index : index + 2], "little")
            cluster = word >> 4 if cluster & 1 else word & 0xFFF
        lbas = [data_lba + (c - 2) * spc + s for c in clusters for s in range(spc)]
        data = b"".join(raw[lba * bps : (lba + 1) * bps] for lba in lbas)[:size]
        files[name] = (clusters, lbas, data)
    return reserved, spf, root_lba, data_lba, files
