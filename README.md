# FatFloppy

FatFloppy is a PyQt6-based graphical utility for browsing and managing vintage floppy disk images and physical disks via Greaseweazle hardware. It supports FAT12, CP/M, native Altair DOS and Disk BASIC, North Star DOS, HDOS, Commodore CBM DOS, DEC RT-11, and Apollo DOMAIN filesystems (wbak backups and native AEGIS volumes) across multiple disk image formats (IMG, IMD, H17, MITS DSK, NSI, D64/D71/D81, Apollo floppy, and Teledisk TD0 archives). This is an **alpha version**, with core features working but more to come.

[![License: Unlicense](https://img.shields.io/badge/License-Unlicense-yellow.svg)](https://unlicense.org)

![FatFloppy browsing a Heathkit H17 CP/M disk image, with MOVCPM17.COM selected and its blocks highlighted in green on the logical disk map.](assets/screenshots/fatfloppy-disk-map.png)

*A CP/M disk in a Heathkit H17 image: files and disk information on the left,
with a color-coded logical disk map on the right.*

## Key Features

- **Multiple Filesystems**: FAT12, CP/M, Altair DOS and Disk BASIC, North Star DOS,
  HDOS, CBM DOS, DEC RT-11, and
  Apollo DOMAIN wbak and AEGIS (read-only) support, including many
  non-standard vintage layouts (no-BPB DOS, DEC Rainbow, 86-DOS,
  hard-sectored Heath H17 / MITS Altair CP/M, and more)
- **Multiple Formats**: IMG, IMD, H17, MITS DSK, NSI, Commodore D64/D71/D81,
  Apollo DOMAIN floppy, and Teledisk TD0 archives (read-only, including
  "advanced"-compressed files); error-byte D64/D71 variants preserved;
  42-track D64 images open read-only
- **Physical Disk Access**: Greaseweazle hardware integration
- **File Operations**: Read, write, delete files, and create directories
- **Create & Format**: Make new blank images and format them to a chosen profile
- **Drag and Drop**: Extract files to your OS or add files to the disk
- **Interactive disk map** with sector inspection, export and links to owning files
- **Find** by filename, stored file contents or decoded disk bytes
- **Format Detection**: Content-based auto-detection picks the right driver and
  format from the file's contents (not just its extension), or allows custom
  parameters

## What's Supported

| Filesystem | Read | Write | Image formats | Notes |
|---|:-:|:-:|---|---|
| **FAT12** (DOS 1.x–3.x) | ✓ | ✓ | IMG, IMD, TD0 | incl. no-BPB DOS 1.x, DEC Rainbow RX50, 86-DOS |
| **CP/M 2.2** | ✓ | ✓ | IMG, IMD, H17, MITS DSK, TD0 | many OEM layouts; unknown DPBs inferred from the disk |
| **Altair DOS / Disk BASIC** | ✓ | — | MITS DSK | 8" and 5.25" Mini-Disk, including data-only media |
| **North Star CP/M** | ✓ | — | NSI, raw IMG/DSK | single density, double density with 1 or 2 KiB blocks, double-sided |
| **North Star DOS** | ✓ | — | NSI, raw IMG/DSK | Horizon single and double density, one or two sides |
| **HDOS** (Heath/Zenith) | ✓ | ✓ | IMG (H8D), H17 | H17/H37/H47 controller geometries |
| **CBM DOS** (Commodore 1541/1571/1581) | ✓ | ✓ | D64, D71, D81 | REL files, 1581 partitions; error-byte variants preserved; 42-track D64 read-only |
| **RT-11** (DEC RX01/RX02/RX50) | ✓ | ✓ | IMG, IMD, TD0 | physical & logical sector-order conventions auto-resolved |
| **Apollo DOMAIN wbak** backups | ✓ | — | Apollo IMG | split backup sets reassembled across volumes ("insert next floppy") |
| **Apollo AEGIS** native (SR9) | ✓ | — | Apollo IMG | boot/utility floppies; SR10 recognized but not claimed |

**The container can limit writes.** TD0 is read-only. An H17 image marked
read-only or an IMD archive with repeated sector or track identities also
opens for inspection. Keep the original capture when converting an archive.
A sector image may omit timing, comments and other capture metadata.

**Physical drives open read-only by default.** Greaseweazle supports
soft-sectored FM/MFM media. The physical drive dialog offers experimental
writes for the current session. Keep the same disk inserted throughout.
Comparing previously read sectors can miss a swap between similar disks.
Use expendable media only. An interrupted or
failed track write can leave a disk partly changed even when verification
reports an error. Keep the original disk write-protected and work on an image.

Use image files for hard-sectored Heath H17, MITS Altair and North Star
disks, Commodore 5.25" GCR media, Apollo floppies and RT-11 volumes.

## Installation

### Windows

Download the latest installer from [Releases](https://github.com/briskspirit/FatFloppy/releases):

1. Run `FatFloppy-{version}-Windows-Setup.exe`
2. Follow the installation wizard
3. Launch from Start Menu or desktop shortcut

**Requirements**: Windows 10 or later (64-bit)

### macOS

Download the latest DMG from [Releases](https://github.com/briskspirit/FatFloppy/releases):

1. Open the DMG and drag FatFloppy.app to Applications folder

The local 0.3.0 builds with Qt 6.12 require macOS 14.4 or newer. Each app
declares the minimum system version required by its bundled libraries.
The builds use ad-hoc signing and have no Apple notarization.

### Linux

Download the latest AppImage from [Releases](https://github.com/briskspirit/FatFloppy/releases):

1. Make the AppImage executable:
   ```bash
   chmod +x FatFloppy-{version}-x86_64.AppImage
   ```
2. Run it:
   ```bash
   ./FatFloppy-{version}-x86_64.AppImage
   ```

**Double-click to run**: On Ubuntu 24.04+, you may need to enable executable text files to run on double-click:
- Open Files (Nautilus) → Preferences → Behavior
- Under "Executable Text Files", select "Run them" or "Ask what to do"

**FUSE requirement**: If you get a FUSE error, either install FUSE2 or run:
```bash
./FatFloppy-{version}-x86_64.AppImage --appimage-extract-and-run
```

**Greaseweazle USB access**: To use physical floppy drives with Greaseweazle, install the udev rule:
```bash
# Download the rule (or extract from AppImage at usr/share/doc/fatfloppy/)
wget https://raw.githubusercontent.com/keirf/greaseweazle/master/scripts/49-greaseweazle.rules

# Install it
sudo cp 49-greaseweazle.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger

# Physically unplug and reconnect your Greaseweazle
```

### From Source

**Requirements:**
- Python 3.9+
- PyQt6
- Greaseweazle (for physical disk access)

**Install:**
```bash
git clone https://github.com/briskspirit/FatFloppy.git
cd FatFloppy
pip install -e ".[dev]"
```

## Usage

```bash
fatfloppy
fatfloppy "path/to/disk image.img"
```

Open a disk with **File > Open Disk Image File** or **File > Open Physical
Floppy**. Check the image name, filesystem, layout and write status above
the browser. **Saving, adding and deleting update the open image immediately.**
To work on a copy, use **File > Save As…** before editing. After a successful
export FatFloppy opens the new image.

- If several CP/M layouts fit, the disk opens read-only. Use **File > Reopen
  with profile…** to select a layout you can confirm from the original system
  or known file contents. Different layouts can show the same filenames but
  read different bytes.
- In the file list, press **Return** to open a file or folder, **F3** to view
  a file and **Alt+Up** or **Backspace** to go up. Toggle the date, size and
  attributes under **View > File Columns**.
- The disk map shows logical order. Hover over a sector for its recorded ID.
  Use **Switch Head** when a double-sided disk displays one side at a time.
  Commodore images show all logical tracks in one view, including both sides
  of D71 and D81 disks. The format profile lists usable capacity. The
  **Filesystem** panel shows the actual free blocks from the allocation map.
- If another program or window changed the open image, save pending text
  using **File > Save Edited File to Computer…** before reopening. This
  writes a single file to the host and keeps the editor changes pending.

### Inspecting a disk

Click a sector to place the cursor. The outline and dot follow the cursor
while the green fill continues to show the selected file. Crosshatching
indicates damage or unavailable data. Use the arrow keys to move on the
visible side, or **Go to Sector** to jump by LBA or cylinder, head and index.
All start at zero. The sector ID comes from the recording or the active layout
and may differ from the index. LBA counts described sectors in cylinder and
head order, even on mixed-size tracks. It skips tracks absent from the layout.

Zoom with the wheel, pinch or **+** and **−**. Drag the enlarged disk to pan.
**Home** or **Fit** restores the full map. **Escape** clears the cursor.

Double-click a sector or press **Enter** on the map to open the read-only
**Sector Inspector**. It shows decoded bytes, their offsets and ASCII, along
with any capture warnings. **Previous** and **Next** can cross disk sides.
On a physical drive, choose **Inspect** to read after moving the cursor.
**Copy Hex** copies the payload. **Export** writes it to a host file.
Incomplete sectors cannot be exported. Damaged data needs a new destination.

Right-click a file and choose **Show on Disk** to highlight its first mapped
byte range in both hex and ASCII. Hover over the file name in the inspector to
see every mapped range in that sector. **Show File** returns to the browser row.
If several entries share a sector, choose one from **Show Files**. Space outside
the file can belong to its allocation without contributing bytes to its contents.

### Finding data

Use **Find** (Ctrl+F or ⌘F). Double-click a result to navigate. Expand a
multi-sector result to inspect each part of the match. Ctrl+G or ⌘G advances
to the next result. Add Shift to go back.

| Scope | What the search covers |
| --- | --- |
| File names | Part of a displayed name or a wildcard such as `*.COM` or `DISK?.TXT` in any folder |
| File contents | Mapped bytes of stored files in file order, including fragmented files and record padding |
| Disk bytes | Decoded sectors in map order, including unused space, file slack and filesystem metadata |

Disk search also works without a recognized filesystem. For byte searches,
choose ASCII, CP437, PETSCII or Hex. A hex query such as `41 ?? 43` matches
any single byte between `41` and `43`. PETSCII uses FatFloppy’s filename
mapping, with `~hh` for an escaped byte. Searches use the mounted disk,
excluding unsaved editor text, missing sector data, synthesized gaps and
other volumes of a backup set. A complete but suspect capture remains
searchable with a warning. Byte patterns can contain up to 1,024 bytes.
Find stops at 1,000 matches or 8,192 contributing ranges, whichever comes first.

### Import, extraction and recovery

Import by dropping files or folders into the file list or choosing **Add
File**. Each top-level item is a separate operation. For image files, a
folder and its contents commit together. A failed folder import leaves earlier
successful imports in place. Imports create new entries. To change an existing
text file, open it in the editor and choose **Save File Changes**.

Use **Extract** to copy files or directories to the computer. For a batch,
choose a destination with no matching files or folders. A conflict stops the
batch before the first copy. Single-file extraction can replace a file after
confirmation. FatFloppy refuses to replace the open image or its aliases.
When a read yields partial or damaged data, choose a new filename and check
the transfer summary. Keep the source until you have verified the recovery.

For HDOS, extraction and the hex viewer include the complete stored sectors.
The text editor hides trailing zero padding and rebuilds it on save. Files
that cannot round-trip through the editor and write-protected files open as
read-only previews.

### CBM DOS (D64/D71/D81) Notes

- **File types**: file names take c1541-style type suffixes — `,p` (PRG, the
  default when no suffix is given), `,s` (SEQ), `,u` (USR), and `,r:<len>`
  (REL with a record length of 1-254). A comma that does not parse as a type
  code stays part of the file name.
- **Writes**: rewriting an existing name uses scratch-and-replace semantics
  (like CBM DOS `@0:`), and REL files get proper side sectors (plus super
  side sectors on the 1581).
- Selecting a REL file fills its data blocks in bright green and outlines
  the side sectors and super side sectors in amber. These index blocks are
  searchable in **Disk bytes** and excluded from **File contents**.
- **Partitions (D81 only)**: creating a folder named `NAME,<sectors>` makes a
  1581 partition formatted as a browsable sub-directory (`NAME` alone
  defaults to 120 sectors; the size must be at least 120 sectors and a
  multiple of 40, i.e. whole tracks).

### RT-11 Notes

- **Media**: DEC RX01, RX02, and RX50 floppy volumes, as raw images, IMD,
  or TD0 archives.
- **Sector order**: archives store the same RT-11 floppy in two conventions —
  raw physical sectors (the DEC handler's 2:1 interleave with track skew and
  an unused track 0) or a plain logical block stream. FatFloppy resolves the
  actual convention by scoring the directory structure under each candidate
  view, so both open correctly even when the file sizes are identical, and
  writes go back through the same mapping.
- **Names**: 6.3 file names in the RAD50 character set; typed names are
  validated, imported host names are mapped into it with digit-suffix
  de-duplication (see Filenames on Import/Export below).
- **Timestamps**: real RT-11 date words — genuine dates on listing, today's
  date stamped on import (RT-11 stores no time of day).
- **Contiguous files**: RT-11 files are contiguous block runs. Writes use
  first-fit allocation and split directory segments exactly as RT-11 does,
  and deleting a file leaves its empty slot in place (real RT-11 only merges
  free space when you run SQUEEZE) — so a churned disk can reject a file
  that would fit in total free space; the disk info panel reports this
  fragmentation.
- **Check**: a VALIDATE-style filesystem check walks the directory segment
  chain and flags overlapping file runs, runs past the end of the device,
  broken or cyclic segment links, and missing end-of-segment markers.

### MITS Altair DOS and Disk BASIC

On both native Altair and North Star DOS disks, the browser shows bytes
outside printable ASCII as hex in angle quotes, such as `‹A4›`. An Altair
name made of spaces appears as `‹20›`. Case-distinct names remain separate.

Open an 8-inch or Mini-Disk `.dsk` with **Open Image**. The native reader
uses the file number, byte count, checksum and link in each 137-byte frame.
A bare dump of 128-byte payloads lacks those fields. **Save As** makes an
exact DSK copy. The existing CP/M writer remains available on CP/M media.

- Double-click a tokenized program or press **F3** to see a read-only
  Altair BASIC listing. Numeric constants are rounded for display.
  Hex, Find and extraction use the original stored bytes. Unrecognized
  programs retain the standard text and hex previews.
- Sequential files follow recorded links in order. Extraction retains the
  final byte count, including any trailing zero or control characters.
- Random files contain two index sectors. The map outlines those separately.
  Extraction includes all allocated 128-byte records after the index, which
  may include records the program never wrote.
- A file marked **DMG** has a broken chain, bad checksum or conflicting
  ownership. Use the sector inspector to examine the disk. FatFloppy
  refuses to assemble such a file from suspect sectors.
- Boot-only media without a directory can be inspected as sectors.

The layout follows [Altair DOS Appendix B](https://deramp.com/downloads/altair/software/manuals/Altair%20DOS%20User%27s%20Manual.pdf#page=105),
[Disk BASIC Appendix H](https://deramp.com/downloads/altair/software/manuals/BASIC%20Manual%2077%20%284.1%29.pdf#page=120)
and the [Mini-Disk addendum](https://deramp.com/downloads/mfe_archive/010-S100%20Computers%20and%20Boards/00-MITS/30-Disk%20Storage%20Devices/Disk%20Layout.pdf).

### North Star Horizon

Use **Open Image** for a controller-order `.nsi`, `.img` or `.dsk` dump.
These images open read-only. **Save As** copies the original bytes. The
physical drive and blank-image dialogs omit the hard-sector layouts.

| Layout | Image bytes | Logical tracks | Bytes per sector |
|---|---:|---:|---:|
| Single-sided, single density | 89,600 | 35 | 256 |
| Single-sided, double density | 179,200 | 35 | 512 |
| Double-sided, double density | 358,400 | 70 | 512 |

Each track holds ten sectors. On a two-sided disk the second side runs
from cylinder 34 back to 0. Select a sector in the map to see the physical
side and cylinder.

North Star DOS uses the first four sectors for its directory. The browser
shows file types and GO addresses. Disk information lists volume annotations,
directory aliases and counts of shared sectors. Extraction preserves whole
sectors, including any unused bytes at the end of a BASIC program. A slash
in a name such as `CHESS/SD` belongs to that file. FatFloppy substitutes a
safe character when saving it to the host.

For CP/M, FatFloppy checks the format marker or a known single-density
BIOS parameter block against the file allocations. This distinguishes the
two 175 KiB layouts. For 175 KiB data disks with two erased system
tracks, the Lifeboat default must be the only consistent match across
the two block sizes and nine sector steps. Ambiguous images stay in sector
view. Keep the `.nsi` extension on unidentified or manually selected images
so that a fresh open retains the read-only layout. **Reopen with profile** allows manual selection when you know which
layout the original system used. Double-density CP/M uses sector order
`0 5 1 6 2 7 3 8 4 9`. The sector inspector still shows the controller order.
See the [Lifeboat CP/M supplement](https://deramp.com/downloads/north_star/software/manuals/Lifeboat%20CPM%2022.pdf#page=22)
and [single-density BIOS source](https://deramp.com/downloads/north_star/horizon/single_density_controller/disk_images/cpm/BIOS.ASM).

A supported-size `.nsi` with no trustworthy directory still opens for sector
inspection. See [System Software, Appendix A](https://deramp.com/downloads/north_star/software/manuals/System%20Software%20(NSDOS%205.x).pdf#page=29),
the [1980 length correction](https://deramp.com/downloads/north_star/software/manuals/System%20Software%20Addendum.pdf#page=2)
and [FLOP2PC](https://deramp.com/downloads/north_star/horizon/double_density_controller/disk_image_transfer/FLOP2PC.ASM).

### Apollo DOMAIN wbak Notes

- **Read-only**: Apollo floppies are archival backup media; FatFloppy opens
  them read-only.
- **Container**: `.img` files of exactly 1,261,568 bytes (77×2×8×1024)
  carrying the `APOLLO` physical-volume signature.
- **Browsing**: each `wbak` backup tree on the disk mounts as a directory
  hierarchy with the genuine Apollo timestamps.
- **Damage handling**: files damaged on the medium are flagged `DMG` and read
  back with their holes zero-filled; a file cut by the end of the volume is
  flagged `PARTIAL` and reads back as the available prefix.
- **Split backup sets**: extracting a file cut at end-of-volume prompts to
  open the next volume image of the backup set and stitches the pieces
  together; picking an image from the wrong set (or the wrong volume of the
  right set) is detected and re-prompted, and chains of any length are
  followed volume by volume (N-volume sets prompt once per missing volume).
  Declining extracts the available prefix as before; drag-out to the host and
  extraction from physical media (Greaseweazle) always extract the available
  prefix without prompting (a modal dialog cannot interrupt a drag or a
  worker-thread read).
- **AEGIS disks**: AEGIS-filesystem (native) Apollo floppies are detected
  separately and browse as native volumes — see the next section.

### Apollo AEGIS Notes

- **Read-only**: native AEGIS volumes open read-only, like the wbak media.
- **Browsing**: SR9-era AEGIS boot/utility floppies mount as the volume's
  real directory tree with the genuine Apollo timestamps and object types
  (`TEXT`, `OBJ`, `SYSBOOT`, ...); managed objects (text/record/hdru) read
  back with their 32-byte storage headers stripped, the same view AEGIS
  itself presents.
- **Verified structures**: detection and the filesystem check walk the real
  on-disk structures — PV/LV labels, the VTOC and its index blocks, and
  every file map — and reconcile the resulting block ownership against the
  volume's BAT bitmap (clean volumes reconcile perfectly).
- **Damage handling**: entries whose VTOCE is missing or whose file map
  points off-volume are flagged `DMG` and read back with holes zero-filled
  instead of failing the volume.
- **SR10 disks**: SR10-or-later volumes (a different VTOCE layout) are
  recognized as AEGIS but deliberately not claimed, so they are never
  misread; they open as raw Apollo containers only.

### Filenames on Import/Export

Importing a host file auto-generates a name valid for the target filesystem:
FAT and CP/M get 8.3 names with `~NN` de-duplication; HDOS gets letter-first
8.3 names of letters and digits (other characters become `X`, leading digits
get an `F` prefix) with digit-suffix de-duplication; CBM keeps up to
16 PETSCII characters with `-NN` de-duplication, and commas are neutralized
so type suffixes like `,s` stay deliberate rather than accidental; RT-11 gets
6.3 RAD50 names (characters outside the set become `$`) with digit-suffix
de-duplication. Names you type yourself are validated by the filesystem and
rejected with a clear error instead of being silently truncated. On export,
characters illegal on the host are sanitized (e.g. CBM `COPY/ALL` becomes
`COPY_ALL`) and collisions within the same batch are uniquified.

## Building from Source

See [packaging/macos/](packaging/macos/) for macOS, [packaging/windows/](packaging/windows/) for Windows, and [packaging/linux/](packaging/linux/) for Linux build instructions.

```bash
# macOS
pip install -e ".[dev]"
make dmg  # Creates DMG installer

# Windows PowerShell
pip install -e ".[dev]"
pip install pyinstaller pillow
.\packaging\windows\build_windows.ps1  # Creates installer

# Linux
pip install -e ".[dev]"
pip install pyinstaller
make appimage  # Creates AppImage (requires linuxdeploy and ImageMagick)
```

### Verification and diagnostics

Run `python -m pytest tests/software` for the software suite. The opt-in
corpus test reads images from `FATFLOPPY_TEST_IMAGES`. After a PyInstaller
build, run `python packaging/check_bundle.py <path-to-frozen-executable>`
to check the version, plugin registries and file hashes from reference images.
Set `FATFLOPPY_LOG_LEVEL=DEBUG` before starting FatFloppy to log individual
sector operations. The default level is `INFO`.

## Known Limitations

- **Save As** verifies conversions against the source and reopens the result
  before publishing it. Some conversions are refused, including raw IMG
  output that would lose sparse sector IDs and IMD output for 2.88 MB disks.
  A conversion also stops if missing IMD or TD0 sectors would be filled
  with zeros. Preserve the original capture and its error information.
- A disagreement between FAT copies can prevent writes. FatFloppy does not
  choose a copy to repair automatically.
- Progress windows cover conversions, batch transfers and physical operations.
  Some operations, including interactive multivolume recovery, still run on
  the UI thread.
- The map displays one allocation unit per sector. A custom CP/M format that
  packs multiple allocation blocks into one sector can show unknown units.
- Physical writes still need qualification on expendable disks with a second
  reader. Hardware tests are separate from the software suite.

## Contributing

This is a hobby project, and contributions are welcome! Please:

- Report bugs or suggest features via issues.
- Submit pull requests for fixes or enhancements.
- Test on macOS, Windows, or Linux to help ensure compatibility.

## License

[Unlicense License](https://unlicense.org).

## Acknowledgements

- [Greaseweazle](https://github.com/keirf/Greaseweazle) hardware and software by Keir Fraser
- [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) for the GUI framework
- [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) font by JetBrains
