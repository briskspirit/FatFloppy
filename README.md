# FatFloppy

FatFloppy opens vintage floppy disk images and shows how the files fit on
the disk. Follow a file down to its sectors, search the stored bytes, and
extract what you find. You can also create and edit supported images or
read and write supported physical disks with a Greaseweazle.

[![License: Unlicense](https://img.shields.io/badge/License-Unlicense-yellow.svg)](https://unlicense.org)

[Downloads](https://github.com/briskspirit/FatFloppy/releases) ·
[Changelog](CHANGELOG.md) · [Supported formats](#whats-supported) ·
[Installation](#installation) · [Greaseweazle](#using-a-greaseweazle) · [Using the disk map](#inspecting-a-disk) ·
[Building from source](#building-from-source)

**New in 0.3.0** · Search a disk by
filename, text or hex, then follow a match to its sector on the interactive
map. You can also [edit verified Altair and North Star images](#editing-altair-and-north-star-images)
and replace programs while keeping their original file types.

![A North Star DOS disk in dark mode. PUZZLE is selected, its sectors are bright green and the inspector highlights a search match in sector 350.](assets/screenshots/north-star-search.png)

*An 11-byte search match in `PUZZLE` on a North Star Horizon disk. The
inspector shows the same bytes in hex and ASCII, their position in the file,
and the original side and cylinder.*

## Try it with a sample disk

1. Download the small [North Star DOS sample](tests/resources/northstar/synthetic_horizon.nsi?raw=true)
   or open it from a checkout. Choose **Open Image** and select
   `synthetic_horizon.nsi`.
2. Press **Ctrl+F** or **⌘F**, choose **File names**, and search for `HELLO`.
   Double-click the result. The bright green sector belongs to that file.
3. Press **F3** to read the greeting. Return to **Disk Map** and double-click
   the highlighted sector to inspect its bytes. **Extract** saves the file
   to your computer.
4. To try an edit, choose **Save As** and give the disk copy a new name.
   Open `HELLO` in that copy, change the greeting and choose **Save File
   Changes**. Reopen the copy to check your edit. The original sample
   still contains the first greeting.

The [MITS Mini-Disk sample](tests/resources/mits/synthetic_altair_mini.dsk?raw=true)
also contains a file named `HELLO`. Both samples are synthetic. For details
on original disks, see [MITS Altair](#mits-altair-dos-and-disk-basic) and
[North Star](#north-star-horizon).

**FatFloppy is alpha software.** Preserve an untouched copy of each capture.
A successful edit on a writable image updates that image immediately.
Check the write status above the browser before changing a file.

## What's Supported

FatFloppy examines the image contents to identify the disk layout. You
can create a blank disk with **Create Image** or work on a copy of an
existing disk. On writable filesystems, drag files into the browser to
add them. Drag files out or use **Extract** to copy them to the host.

| Filesystem | Read | Write | Image formats | Notes |
|---|:-:|:-:|---|---|
| **FAT12** (DOS 1.x–3.x) | ✓ | ✓ | IMG, IMD, TD0 | incl. no-BPB DOS 1.x, DEC Rainbow RX50, 86-DOS |
| **CP/M 2.2** | ✓ | ✓ | IMG, IMD, H17, MITS DSK, TD0 | many OEM layouts; unknown DPBs inferred from the disk |
| **Altair DOS / Disk BASIC** | ✓ | ✓ | MITS DSK | 8" and 5.25" Mini-Disk, including data-only media |
| **North Star CP/M** | ✓ | ✓ | NSI, raw IMG/DSK | single density, double density with 1 or 2 KiB blocks, double-sided |
| **North Star DOS** | ✓ | ✓ | NSI, raw IMG/DSK | Horizon single and double density, one or two sides |
| **HDOS** (Heath/Zenith) | ✓ | ✓ | IMG (H8D), H17 | H17/H37/H47 controller geometries |
| **CBM DOS** (Commodore 1541/1571/1581) | ✓ | ✓ | D64, D71, D81 | REL files, 1581 partitions; error-byte variants preserved; 42-track D64 read-only |
| **RT-11** (DEC RX01/RX02/RX50) | ✓ | ✓ | IMG, IMD, TD0 | physical & logical sector-order conventions auto-resolved |
| **Apollo DOMAIN wbak** backups | ✓ | — | Apollo IMG | split backup sets reassembled across volumes ("insert next floppy") |
| **Apollo AEGIS** native (SR9) | ✓ | — | Apollo IMG | boot/utility floppies; SR10 recognized but not claimed |

**Check the write status before editing.** Hover over **Read-only** above
the browser to see why an image is protected. Altair and North Star file
edits require a verified filesystem layout. Both Apollo
formats remain read-only.

**The container can limit writes.** Teledisk TD0 archives, including those
with advanced compression, open read-only. An H17 image marked
read-only or an IMD archive with repeated sector or track identities also
opens for inspection. Keep the original capture when converting an archive.
A sector image may omit timing, comments and other capture metadata.

**Physical drives open read-only by default.** FatFloppy supports selected
IBM-style soft-sectored FM/MFM layouts for FAT12, 8-inch
CP/M (including IMSAI), and Heathkit HDOS H37/H47. The development
build also supports hard-sectored [MITS Altair](#mits-altair-hard-sectored-disks),
[Heathkit H17](#heathkit-h17-hard-sectored-disks)
and [North Star](#north-star-hard-sectored-disks) disks.
You can enable experimental writes for the current session. Keep the
same disk inserted throughout.
Comparing previously read sectors can miss a swap between similar disks.
To make a boot floppy from an existing image, open the image and use the
matching **File > Write … Floppy** command. This also works on blank media.
Use expendable media only. A failed write can leave some tracks changed
even when verification reports an error. Keep the original disk write-protected and work on an image.

Use image files for Commodore media, DEC Rainbow, Apollo floppies and RT-11 volumes.
The drive picker lists only compatible recording profiles. A file that opens
as an image may need a different recording codec on the physical drive.

## Installation

Get the package for your system from [Releases](https://github.com/briskspirit/FatFloppy/releases).
The filenames below are for 0.3.0. Compare the SHA-256 checksum for your
download with its entry in `SHA256SUMS` before opening it.

### Windows

On 64-bit Windows 10 or later, run `FatFloppy-0.3.0-Windows-Setup.exe`.
The installer offers optional **Open with** entries for `.img`, `.ima` and
`.imd` files. To run without installing, extract
`FatFloppy-0.3.0-Windows-Portable.zip` and open `FatFloppy.exe` inside the
extracted folder. Keep the adjacent `_internal` directory with the executable.

### macOS

Choose `FatFloppy-0.3.0-macOS-arm64.dmg` for Apple silicon or
`FatFloppy-0.3.0-macOS-x86_64.dmg` for Intel. Open the disk image and drag
**FatFloppy** to **Applications**.

The Qt 6.12 builds require macOS 14.4 or newer. FatFloppy records the
minimum macOS version required by each bundle. The builds are signed
ad hoc and lack Apple notarization, so macOS may block the first launch.

### Linux

For a 64-bit Intel or AMD machine, open a terminal in the download
directory and run

```bash
chmod +x FatFloppy-0.3.0-x86_64.AppImage
./FatFloppy-0.3.0-x86_64.AppImage
```

If FUSE is unavailable, use the AppImage extraction mode.

```bash
./FatFloppy-0.3.0-x86_64.AppImage --appimage-extract-and-run
```

For Greaseweazle USB access, review the [udev rule](packaging/linux/49-greaseweazle.rules)
and install it from the project root. Reconnect the device afterward.
You can skip this step when working with image files.

```bash
sudo install -m 644 packaging/linux/49-greaseweazle.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
```

### From source

Use Python 3.9 or newer, Git and a virtual environment. The installation
includes PyQt6 and the pinned Greaseweazle library.

```bash
git clone https://github.com/briskspirit/FatFloppy.git
cd FatFloppy
python -m pip install -e ".[dev]"
```

## Usage

```bash
fatfloppy
fatfloppy "path/to/disk image.img"
```

Open a disk with **File > Open Disk Image File** or **File > Open Physical
Floppy**. Check the image name, filesystem, layout and write status above
the browser. To work on a copy, use **File > Save As…** before editing.
After a successful export FatFloppy opens the new image.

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

### Using a Greaseweazle

**Try it without hardware.** From a source checkout with FatFloppy and
pytest installed, run `python -m tests.simulation.demo`. The default demo
has a simulated 360 KiB floppy on Shugart select 2. Try **File > Drive
Diagnostics…**, then **Open Physical Floppy** and **Save As…**. With the
saved image open, choose **File > Write Soft-Sector Floppy…** and reopen
the virtual drive to check the result. Four more demos use the same select line.

- `python -m tests.simulation.demo --altair` opens Lifeboat CP/M 2.2 on a
  virtual 8-inch Pertec FD400. Use **Save As…** to make a `.dsk`, then
  **File > Write MITS Altair Floppy…** to restore it to the virtual drive.
- `python -m tests.simulation.demo --altair-mini` opens a synthetic
  5.25-inch Mini Disk. Try editing `HELLO` with session writes enabled.
- `python -m tests.simulation.demo --h17` loads HDOS 2.0 Software Tools on a
  virtual Siemens FDD100-5. Choose **Open**, then **File > Save As…** to
  save an `.h17disk` copy. The copy opens automatically. Choose **File >
  Write Heathkit H17 Floppy…** to write it back to the virtual drive.
- `python -m tests.simulation.demo --northstar` opens a North Star Horizon
  disk. Use an `.nsi` copy and **Write North Star Floppy…**.

Floppy edits last until you quit the demo. Host files, including exported
images, are real.

1. Insert a write-protected disk. Choose **File > Open Physical Floppy**.
   Leave the port blank for a single board. If several boards are connected,
   enter the serial port, such as `COM4` or `/dev/ttyACM0`. This also applies
   to diagnostics and whole-disk writes. Choose PC **A/B** or Shugart **0–3** to match
   the cable and drive-select jumper. The numbers identify the hardware
   select lines. Check the jumpers to identify each drive in a cabinet.
2. Choose **3.5"**, **5.25"** or **8"** and start with **Auto-detect** for soft sectors.
   For MITS Altair, Heathkit H17 or North Star, select the recording explicitly.
   For 35- or 40-track media in an 80-track 5.25" drive, enable **double step**.
   This reads every other cylinder and accounts for a 360 RPM spindle when
   reading a 300 RPM layout. Writes are disabled in this mode.
3. Open **Drive settings…** if the mechanism needs different timing or a
   specific level on pin 2. Check the summary next to the button before
   opening. An empty setting leaves the board's current value alone.
4. Browse, preview, extract, inspect sectors or search. The progress window
   shows the current cylinder, head and elapsed time. A moving bar means the
   total is still unknown. File batches and disk copies show measured progress.
   **Save As…** copies decoded sectors to an image and verifies the result.
   Cancel during copying to stop after the current track and keep the drive open.
5. Use **File > Close Disk** before changing media. **Reopen with profile…**
   keeps the resolved port and drive settings and resets the write opt-in. Choose a
   profile only if you know the disk layout. Changing the port, drive
   select line or drive size clears timing, pin overrides and write permission.

#### What can I do with a physical floppy?

| Task | Soft sectors (IBM FM/MFM) | Hard sectors (North Star, H17, Altair) |
| --- | --- | --- |
| Browse, view, find and extract files | FAT12, selected 8-inch CP/M including IMSAI, HDOS H37/H47 | Supported native and CP/M layouts |
| Map, search, inspect and export decoded sectors | Read tracks as needed | Use the captured disk |
| Import, replace or delete files | With write permission and a confirmed layout | With write permission and a verified filesystem |
| Save a copy | Decoded sectors | NSI, H17Disk or 137-byte Altair DSK frames |
| Write an entire image to blank media | **Write Soft-Sector Floppy…** for compatible IMG, IMD and TD0 images | Use the matching **File** menu command and correctly punched media |

Double stepping is read-only. Sector inspection is read-only on both images
and drives. The inspector shows deleted data marks on decoded IBM sectors.
A flat sector image drops these marks and the original flux timing. Copying
files alone can leave out the boot sector or reserved system tracks.

#### Check a drive before writing

Close any physical floppy and insert a known-good, write-protected disk.
You can keep an image open. Choose **File > Drive Diagnostics…**, check
the port, drive select and timing, then choose **Run checks**. Only enable
the second head on a double-sided drive. Select the exact hard-sector
recording to check its data.

The report shows firmware, write protection when available, index timing
and speed variation. With suitable media it checks track zero, seeks one
logical cylinder, then returns and compares the two reads. A hard-sector
hole pattern alone cannot identify a filesystem. Use **Copy report** to
save the readings or **Adjust and retry…** to try another setting on
the same port. Clear the port field to run discovery again.
This read-only check cannot measure track pitch, prove full head travel
or test the write circuit.

#### Write a complete soft-sector floppy

For a 360 KiB Compaq or IBM PC boot disk, use a soft-sectored 5.25" DD
floppy and a native 40-track, 48 TPI, 300 RPM drive. A 96 TPI drive can
read back its own narrow tracks and still produce an unreadable disk on
the original machine. Double stepping is read-only.

1. Open a saved, complete image. Check the detected profile. For an early
   DOS image without a BIOS parameter block, use **File > Reopen with
   profile…** and explicitly choose `ibm_5.25_320k` for a 320 KiB Compaq
   DOS disk or `ibm_5.25_160k` for a 160 KiB PC DOS disk. FatFloppy checks
   both FAT copies and the directory and leaves the original boot program
   intact. The sample named `msdos125_compaq_320k.img` reports COMPAQ
   Personal Computer DOS 1.12 at boot.
2. Replace the test disk with an expendable, writable floppy. Choose
   **File > Write Soft-Sector Floppy…**. Check the drive select, recording
   and timing. If several boards are connected, enter the exact port.
   Confirm the target and choose **Review write…**. The final prompt
   identifies the port, drive and image.
3. After confirmation, keep the disk inserted. FatFloppy checks index
   timing and speed, writes each track with immediate readback, writes
   cylinder 0 head 0 last, then reads the entire disk again. Progress
   includes both verification passes. A restore cannot be cancelled once
   started. A failure can leave a partial disk. The source stays open.

The development build supports 30 IBM FM/MFM layouts across FAT12,
8-inch CP/M (including mixed-density IMSAI) and HDOS H37/H47. A matching
profile and complete recording are required. Use **Reopen with profile…**
for ambiguous layouts. H37 requires a disk label that confirms the geometry.
Check drive travel before using an 82-cylinder layout and confirm adapter
wiring on 8-inch drives.

Compatible IMD and TD0 sources retain deleted data marks. FatFloppy
regenerates standard track gaps and rejects incomplete, damaged or
incompatible recordings. The original archive stays intact. Restoring a
disk copies its system tracks but cannot make a nonbootable image bootable
or reproduce arbitrary flux timing and copy protection.

#### Older drives and density selection

Check the manual for the drive connected to the Greaseweazle. In **Drive
settings…**, choose a **Timing preset** or edit individual delays. The
dropdown lists models for the selected drive size and shows **Custom**
after a manual edit that matches no preset. The two Altair presets appear
with their matching recordings. **Board defaults** clears timing overrides.
**Reset all** also clears the pin 2 choice.

Choose the preset by the model on the drive label. It changes timing only.
Choose the recording, double stepping and pin 2 separately. The table gives
FatFloppy's settings, including margins. A dash leaves that timer alone.

| Preset and drive manual | Select (µs) | Step (µs) | Settle (ms) | Motor (ms) | Min. before / after write (µs) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Belt drive | 50,000 | 25,000 | 15 | 1,000 | — / — |
| [Sony MP-F53W](https://ftpmirror.your.org/pub/misc/bitsavers/pdf/sony/floppy/9-975-176-01_MP-F53W_Product_Specifications_Sep85.pdf#page=16) | 10 | 6,000 | 15 | 1,000 | 100 / 925 |
| [TEAC FD-35HFN-22](https://ftpmirror.your.org/pub/misc/bitsavers/pdf/teac/FD-35HFN_Specification.pdf#page=24) | 10 | 4,000 | 15 | 900 | 150 / 700 |
| Shugart SA400 | 50,000 | 40,000 | 15 | 1,000 | — / — |
| [Tandon TM100-1 / -2](https://www.tiffe.de/robotron/misc/Olympia_BOSS/Z80/Doku/Floppy/TM100-1_TM100-2_48TPI_Operating_and_Service_Manual_1983_OCR.pdf#page=24) | 1,000 | 5,000 | 15 | 500 | — / 1,000 |
| [Panasonic JU-475-2](https://www.minuszerodegrees.net/manuals/Panasonic/Panasonic%20JU-475-2%20-%20Application%20Manual%20-%20MSD861002703.pdf#page=31) | 1,000 | 3,000 | 15 | 500 | 100 / 1,100 |
| [TEAC FD-55A / B](https://www.retrocmp.de/fdd/teac/TEAC_FD55_2_Instruction-Manual.pdf#page=57) | 35,000 | 6,000 | 15 | 800 | 100 / 1,000 |
| [TEAC FD-55E / F / G](https://www.retrocmp.de/fdd/teac/TEAC_FD55_2_Instruction-Manual.pdf#page=57) | 35,000 | 3,000 | 15 | 800 | 100 / 1,000 |
| Altair 88-MDS (Mini Disk) | 50,000 | 45,000 | 5 | 1,000 | — / — |
| [Shugart SA800 / SA801](https://deramp.com/downloads/floppy_drives/shugart/SA800%20OEM%20Manual.pdf#page=16) | 35,000 | 8,000 | 10 | 2,000 | — / — |
| [Shugart SA850 / SA851](https://deramp.com/downloads/floppy_drives/shugart/SA850%20OEM%20Manual.pdf#page=18) | 50,000 | 3,000 | 15 | 2,000 | 100 / — |
| Pertec FD400 (Altair 8-inch) | 50,000 | 10,000 | 20 | 5,000 | — / — |

**Min. before write** applies [after changing heads](https://github.com/keirf/greaseweazle-firmware/blob/v1.6/src/floppy.c#L1578-L1586).
**Min. after write** applies [before seeking, changing heads or writing again](https://github.com/keirf/greaseweazle-firmware/blob/v1.6/src/floppy.c#L534-L541).
FatFloppy keeps longer board delays. It stops if the firmware lacks a
requested timer. Before the first read after a side change, FatFloppy
also waits 150 µs, covering the [JU-475-2](https://www.minuszerodegrees.net/manuals/Panasonic/Panasonic%20JU-475-2%20-%20Application%20Manual%20-%20MSD861002703.pdf#page=13)
and [FD-35HFN-22](https://ftpmirror.your.org/pub/misc/bitsavers/pdf/teac/FD-35HFN_Specification.pdf#page=25) read requirements.

- The Sony values account for the [timing corrections](https://ftpmirror.your.org/pub/misc/bitsavers/pdf/sony/floppy/9-975-176-01_MP-F53W_Product_Specifications_Sep85.pdf#page=2).
  The FD-35HFN-22 allows extra time for READY after the spindle reaches speed
  and [more than 650 µs before switching sides](https://ftpmirror.your.org/pub/misc/bitsavers/pdf/teac/FD-35HFN_Specification.pdf#page=26).
- The Panasonic setting covers the longer erase delay in MINI mode.
  The FD-55 groups allow for head loading on select and follow the
  [original series specifications](https://deramp.com/downloads/floppy_drives/teac/Teac%20FD-55%20Brochure.pdf#page=6).
  Check the suffix carefully, especially for later FD-55GFR drives.
- The two 8-inch Shugart settings allow two seconds for a cold AC spindle.
  Confirm the adapter's head-load wiring and power up the drive first.

The **Belt drive** values match the timing of the
[Siemens FDD100-5](https://deramp.com/downloads/floppy_drives/siemens/Siemens%20FDD100-5%20Operation%20Maintenance.pdf#page=16)
used for H17 simulation. Check the drive model and head-load jumper
before applying a preset.

The [SA400 timing diagrams](https://retrocmp.de/fdd/shugart/400/SA400_OEM_Manual_Sep78_OCR.pdf#page=13)
require at least 40 ms between steps and 50 ms from the last step to valid
read data. [Greaseweazle firmware](https://github.com/keirf/greaseweazle-firmware/blob/v1.6/src/floppy.c#L360-L459)
waits the step interval after each step, then adds the settle time. The
SA400 preset allows 55 ms after the final step. The one-second motor delay
after selection also allows the head to load. This preset is for that
mechanism. Other drives used with North Star disks can have different
requirements.

Leave **Pin 2** at **Unchanged** unless the drive or adapter documentation
specifies **High** or **Low**. The level for double density depends on the
mechanism and jumpers. For example, pin 2 is a [disk-change output on the Sony](https://ftpmirror.your.org/pub/misc/bitsavers/pdf/sony/floppy/9-975-176-01_MP-F53W_Product_Specifications_Sep85.pdf#page=12)
and a [density input on the TEAC FD-35HFN-22](https://ftpmirror.your.org/pub/misc/bitsavers/pdf/teac/FD-35HFN_Specification.pdf#page=21).
Some 8-inch adapters use the line for a different signal. An explicit
override requires a board that can read and set pin 2.
See the [Greaseweazle pin options](https://github.com/keirf/greaseweazle/blob/623f6d369904c60b3ba61ca9a90934d77723bfa4/src/greaseweazle/tools/read.py#L247-L251).

FatFloppy applies overrides before starting the motor, including the initial
speed measurement, and restores the previous settings after each batch.
A USB disconnect can prevent restoration. Check the board before using
another drive if a restore fails. These options affect the drive interface
even when the disk is open read-only.

For file edits on a mounted soft-sector disk, keep the original disk
inserted after a failure.
**Close Disk** offers **Retry**, **Discard** and **Cancel** when tracks
are pending. Discard
releases the drive without further writes. It cannot undo tracks already
written. A whole-image restore has no pending edits to retry on close.

#### MITS Altair hard-sectored disks

In **Open Physical Floppy**, choose the drive size and matching **MITS
Altair** recording. Both layouts use one head. They require punched media
with an extra index hole halfway between the last and first sector holes.

| Disk | Tracks | Sector holes | Speed | FM rate | Saved DSK |
| --- | ---: | ---: | ---: | ---: | ---: |
| 88-DCDD, 8-inch | 77 | 32 | 360 RPM | 250 kbps | 337,568 bytes |
| 88-MDS, 5.25-inch Mini Disk | 35 | 16 | 300 RPM | 125 kbps | 76,720 bytes |

- Check that the Greaseweazle sees **33 or 17 pulses per turn**. Keep
  the index mask short. Some [8-inch drives](https://nfggames.com/X68000/Documentation/Floppy%20Drives/Shugart/SA800%20SA801%20OEM%20Manual.pdf#page=21)
  separate the sector and index signals. Use a compatible adapter that
  delivers both to the board's index input.
- Use the **Pertec FD400** or **Altair 88-MDS** timing preset only for a
  matching mechanism. For 8-inch writes, check how the adapter handles
  write current. Choose **TG43** only when the adapter expects this
  [active-low signal on pin 2](https://github.com/keirf/greaseweazle/blob/623f6d369904c60b3ba61ca9a90934d77723bfa4/src/greaseweazle/tools/write.py#L65-L69).
  FatFloppy drives the line high on tracks 0–42 and low on 43–76 during
  writing. Leave it unchanged if the adapter generates TG43 itself.
- A double-stepping 5.25-inch drive can read Mini Disks at 300 or 360 RPM.
  Use a single-stepping 48 TPI drive at 300 RPM to write them.

**Capture an original.** Start write-protected. FatFloppy checks two
complete revolutions and keeps all 137 bytes per sector in physical slot
order. **Save As…** saves a `.dsk`, including boot records, links, checksums
and unused bytes. The disk map shows the 128-byte filesystem payloads.
If the image reader cannot identify the capture, keep the saved frames
for analysis. The physical disk stays open. An incomplete or conflicting
flux read stops the capture.

**Make a boot disk.** Open a bootable Altair `.dsk` for the right controller
and memory configuration. Choose **File > Write MITS Altair Floppy…**,
review the destination, then confirm the overwrite of an expendable disk.
Use [Greaseweazle firmware 1.6 or newer](https://github.com/keirf/greaseweazle-firmware/blob/master/RELEASE_NOTES#L6-L10).
The writer accepts a punched blank. It checks frame addresses and checksums,
ignores trailing emulator padding and reports recognized native fill slots
before copying them literally. A dump of 128-byte payloads lacks the required
frame data. Every track gets immediate readback followed by a full-disk check.

**Edit files on a floppy.** Enable experimental session writes only on a
working copy. FatFloppy checks the Altair DOS or Disk BASIC catalog and
allocation map. CP/M edits require a recognized Lifeboat or Altair CP/M 2.2
BIOS layout and consistent allocation. FatFloppy tests each edit on a
temporary DSK, rechecks the whole original and writes only changed tracks.
After a failed write, close and recapture the disk before using it again.
These paths have been tested in simulation. Physical qualification is pending.

#### Heathkit H17 hard-sectored disks

**Experimental, in the development build.** Use a 5.25" disk with ten sector
holes and one extra index hole. The drive must report all eleven pulses.
If the pulse check fails, check the medium, drive index output and
Greaseweazle index mask. A long mask can hide the short intervals.

**To read a disk**, choose **File > Open Physical Floppy**, select **5.25"**
and choose the H17 recording. Check the number of sides and the track
pitch before starting. The two 200 KiB layouts are different.

| Tracks per side | Sides | Capacity | Drive for writing |
| ---: | ---: | ---: | --- |
| 40 | 1 | 100 KiB | 48 TPI |
| 40 | 2 | 200 KiB | 48 TPI, two heads |
| 80 | 1 | 200 KiB | 96 TPI |
| 80 | 2 | 400 KiB | 96 TPI, two heads |

Use a 300 RPM drive. Double stepping to read 40-track disks on an 80-track
drive also works at 360 RPM and always opens read-only. FatFloppy checks
both sync bytes, the track and sector IDs, FM clocks and both checksums
in every record. A missing sector stops the capture. Canceling a read
discards the partial disk. Once a read finishes, you can browse, search
and inspect sectors with the motor off.

**Save As…** defaults to [H17Disk](https://heathkit.garlanger.com/diskformats/h17disk-v2_0_0.pdf#page=7).
It keeps the physical sector order, header track numbers and per-sector
volumes, even on a disk without a recognized filesystem. Keep the original
flux dump for timing or recovery work. Raw H8D copies omit the headers and
are offered only for layouts FatFloppy can reopen and compare file by file.
Use H17Disk for 80-track single-sided captures.

**To make a floppy from an image**, start with a bootable image for your
machine and controller if you want to boot it. A freshly formatted HDOS
data disk has no operating system.

1. Open a complete `.h17disk` or `.h17` image. FatFloppy checks recorded
   headers and data before offering a destination. For raw `.h8d`, `.img`
   or `.dsk` files it requires a matching HDOS label or the supported Heath
   CP/M BIOS layout. Review the generated headers before writing.
2. Choose **File > Write Heathkit H17 Floppy…**. Use a blank or expendable
   hard-sectored disk, the correct drive from the table and
   [Greaseweazle firmware 1.6 or newer](https://github.com/keirf/greaseweazle-firmware/blob/master/RELEASE_NOTES#L6-L10).
   Check the port, drive select, delays and pin 2. Enable overwriting
   and confirm the target. The selected recording determines which
   cylinders and heads are replaced.
3. Keep the disk inserted. FatFloppy aligns each track to the measured
   holes, reads it back immediately and checks the entire recording
   again. For initial hardware qualification, read the copy on a second
   drive and try it on the Heathkit before trusting it.

**To edit files on a floppy**, opt in when opening a verified HDOS volume
or a 40-track single-sided Heath CP/M 2.2 disk with a matching BIOS and
sector translation table. Ambiguous layouts stay read-only. FatFloppy
checks the edit on an H17Disk copy, compares the original disk again and
rewrites only changed tracks. It rechecks each target after seeking and
verifies the complete disk afterward. A failed write can leave partial
changes. Reopen the disk to inspect it. Closing never retries the write.

#### North Star hard-sectored disks

**Experimental, in the development build.** Use a 5.25" drive that reports
all ten sector holes and the extra index hole. A regular soft-sector disk
cannot substitute for this media. FatFloppy checks the pulse pattern and
spindle speed before writing.

**To read a disk**, choose **File > Open Physical Floppy**, select **5.25"**
and choose **North Star SSSD**, **SSDD** or **DSDD**. The
[image sizes and layouts](#north-star-horizon) below use the same order.
Check the side count yourself. A single-sided recording can look identical
to the front of a double-sided disk. Double stepping in an 80-track
mechanism is read-only at 300 or 360 RPM.

FatFloppy reads all 35 or 70 tracks before opening the browser. Cancel
between tracks to discard a partial read. An unreadable sector stops the
capture. Browse, search, inspect and export from that snapshot without
running the motor again. **Save As** makes a verified copy in controller
order. Choose `.nsi` to preserve the layout even if the filesystem is
unknown. Close the disk before changing floppies.

**To make a floppy from an image**, use an expendable hard-sectored disk,
a 300 RPM, 48 TPI mechanism with the required number of heads and
[Greaseweazle firmware 1.6 or newer](https://github.com/keirf/greaseweazle-firmware/blob/master/RELEASE_NOTES#L6-L10).
The pinned host library is separate from the firmware on the board.

1. Open a complete North Star image. For a boot disk, start with a bootable
   dump for the machine, controller and memory configuration you have.
2. Choose **File > Write North Star Floppy…**. Check the port, drive select,
   timing and density pin. The image determines the recording.
3. Enable overwriting and review the target. The disk may be blank. Only
   the selected sides and 35 cylinders are replaced. Keep the disk inserted
   through the final verification pass. The source image stays open.

**To edit files on a floppy**, enable writes when opening a verified North
Star DOS or CP/M disk. FatFloppy checks each edit on a temporary NSI,
rereads the whole original to check for changes, then writes only the
changed tracks, leaving the directory track until last. For both kinds of write it checks the bytes
and sync timing on newly recorded tracks and rereads the entire selected
layout. If an update fails, some tracks may have changed. Reopen the disk
to inspect it. Closing a failed North Star session never retries a write.

### Inspecting a disk

[See a Heathkit H17 disk with a selected CP/M file](assets/screenshots/fatfloppy-disk-map.png).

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

For HDOS and North Star DOS, extraction and the hex viewer include whole sectors.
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

### Editing Altair and North Star images

1. Open an existing image and use **Save As** to switch to a copy. Keep the
   original capture. Each successful change updates the open image immediately.
2. Choose **Add File** or drop files into the browser to create new entries.
   Open text with **F3** and choose **Save File Changes** after editing.
3. To update a binary, select one file, right-click and choose **Replace
   from Computer…**. Supply the original machine's file bytes, including
   any required program encoding. Check the name and sizes before confirming.
   Replacement keeps the existing file type. **Delete** removes the entry.

FatFloppy stages each change in a temporary image. Before replacing the open
image it reopens the copy automatically, compares the full image bytes and
checks that the same filesystem and layout are still writable. An edit that
fails these checks leaves the open image unchanged. These layouts support
file operations on existing images only. The sector inspector remains
read-only, and blank formatting and physical writes are unavailable.

On both native Altair and North Star DOS disks, the browser shows bytes
outside printable ASCII as hex in angle quotes, such as `‹A4›`. An Altair
name made of spaces appears as `‹20›`. Case-distinct names remain separate.
Both catalogs have one directory. New names use one to eight printable
ASCII characters. Altair disallows trailing spaces. North Star DOS
disallows spaces and commas.

### MITS Altair DOS and Disk BASIC

Open an 8-inch or Mini-Disk `.dsk` with **Open Image**. For physical media,
see [MITS Altair hard-sectored disks](#mits-altair-hard-sectored-disks).
The native reader
uses the file number, byte count, checksum and link in each 137-byte frame.
A bare dump of 128-byte payloads lacks those fields. **Save As** makes an
exact DSK copy. The existing CP/M writer remains available on CP/M media.

- **Add File** creates a sequential file. Sequential replacements can
  grow or shrink. Same-size replacements preserve the sector links, record
  lengths and unused bytes. The writer updates checksums in changed frames.
- Existing random files can be deleted or replaced with exactly the same
  number of data bytes. Use the size shown in the file list. The writer
  preserves both index sectors.
- Broken chains, unaccounted allocation groups or unverifiable frames
  keep the disk read-only.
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
**Save As** copies the original bytes in controller order. See
[North Star hard-sectored disks](#north-star-hard-sectored-disks) to read
a physical disk or write an existing image to blank punched media.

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

On **North Star DOS**, new files use type 0 (`FILE`) and need at least
one byte. Files occupy contiguous whole sectors, so free space in several
gaps may be insufficient. The writer fills the end of the last sector
with zeros. The text editor supports reversible `FILE`, `EDIT` and `XEK`
text. Replacing a `GO` program keeps its load address. A `BASIC` replacement
must match the allocated size, including unused bytes.

The writer protects recognized bootstrap files and keeps at least one
file so the image can still be identified. When the first file marks the
end of an unlisted boot area, it must stay at its original start sector.
Shared extents, ambiguous names and compatibility directories with unknown
allocations keep the disk read-only.

For **North Star CP/M**, FatFloppy checks the format marker or a known
single-density BIOS parameter block against the file allocations. This
distinguishes the two 175 KiB layouts. For 175 KiB data disks with two erased system
tracks, the Lifeboat default must be the only consistent match across
the two block sizes and nine sector steps. These unmarked data disks stay
read-only. Writes require matching system information and a consistent
directory and allocation map. A manual profile cannot bypass those checks.
Ambiguous images stay in sector view. Keep the `.nsi` extension on
unidentified or manually selected images
so a fresh open retains the read-only layout. **Save As** restricts the
suffix when the layout depends on it. Use **Reopen with profile** to
select a layout you can confirm from the original system.
Double-density CP/M uses sector order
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

Start with the [source installation](#from-source) and run
`python -m pip install pyinstaller` in the same environment. Each build
script recreates the project's `build/` and `dist/` directories.

| Platform | Build command | Additional requirements | Output |
|---|---|---|---|
| [macOS](packaging/macos/README.md) | `make dmg` | Native Python for the target architecture | App and DMG in `dist/` |
| [Windows](packaging/windows/README.md) | `.\packaging\windows\build_windows.ps1` | PowerShell, Pillow and Inno Setup 6 | App folder and installer in `dist/` |
| [Linux](packaging/linux/build_appimage.sh) | `make appimage` | ImageMagick and `linuxdeploy` on the executable path | AppImage in the project root |

For a manual build in GitHub Actions, **Build Release** produces downloadable
artifacts. A matching version tag triggers the draft step after every target
builds and passes its bundle check. The draft includes the version's changelog
entry and SHA-256 checksums.

### Verification and diagnostics

Run `python -m pytest tests/software` for the software suite. Run
`python -m pytest -o addopts= -v tests/simulation` to check every eligible
drive layout against the simulated board. Both suites run without USB
hardware. The simulator exercises the pinned client at the USB protocol
boundary.

The soft-sector matrix edits a file on each supported recording, then
reopens the disk from the written flux. The restore suite writes complete
360 KiB and mixed-density IMSAI disks and samples the ends of each
recording region on the other layouts. To write every track of all 30
profiles to blank virtual media, run the longer check from the project root.

```sh
FATFLOPPY_FULL_RESTORE=1 python -m pytest -o addopts= -q tests/simulation/test_soft_sector_restore.py
```

An [independent FM/MFM decoder](tests/software/soft_sector_verifier.py)
checks the recorded flux, including sector addresses, data marks, CRCs
and bytes. A fresh controller reopens each disk and checks file data.
These tests cannot qualify real media or prove a computer will boot.

The [drive timing tests](tests/software/test_drive_mechanics.py)
exercise representative 300 and 360 RPM mechanisms with one or two heads.
They check cold starts, travel across the disk, direction changes, head
switching, double stepping and write delays against [separate mechanical limits](tests/software/timed_soft_board.py).
The tests also shorten individual delays to check that the model detects
the fault. They assume a healthy mechanism and clean media.

For North Star, the simulator independently generates and checks FM and MFM
flux. Its 300 RPM reference model uses nine 20 ms intervals and two 10 ms
intervals per turn, as shown in the
[Shugart SA400 manual, figure 12](https://retrocmp.de/fdd/shugart/400/SA400_OEM_Manual_Sep78_OCR.pdf#page=21).
The preamble, sync and check character follow the
[North Star MDS-A-D manual, pages 29 and 33](https://www.hartetechnologies.com/manuals/Northstar/North%20Star%20MDS-A-D%20Double%20Density%20Manual.pdf#page=29).

Tests vary the initial sector, spindle speed and hole spacing. North Star
uses a ±3% nominal speed check and a conservative 0.8–1.4 ms window for
the first sync byte of a newly written sector, normalized to 300 RPM.
These are software checks. The SA400 demo also checks spin-up, head
loading, step spacing and settling against a virtual clock. It starts with
appropriate delays on the simulated board. The model assumes clean media
and a healthy drive. It cannot qualify the electrical interface, head
alignment, media condition or bootability on an original controller.

The H17 simulator independently generates and decodes
[Heath FM records](https://sebhc.github.io/sebhc/project8080/design_h17.html).
The Siemens model checks drive timing and head travel. New recordings
place header and data sync about 0.750 and 2.125 ms after each sector
hole at 300 RPM, based on the [Siemens SCP captures](https://github.com/keirf/greaseweazle/issues/582).
Double-sided HDOS headers follow the even and odd numbering described in the
[DKH17 manual, page 7](https://heathkit.garlanger.com/software/library/Ultimeth/manuals/DKH17V3.pdf#page=7).
To replay the captures, unpack both SCP files from the issue into a
directory, set `FATFLOPPY_H17_SCP` to that directory and run
`python -m pytest -o addopts= tests/simulation/test_h17_flux.py`.
The test compares both decoded disks with the HDOS fixture and replays
the raw pulses through the virtual board, image export and restore.

The Altair simulator generates FM transitions independently and checks
recordings against the hole positions. It models cold starts and seeks
using the [Pertec FD400 specifications](https://deramp.com/downloads/floppy_drives/pertec/FD400,%20FD5xx%20Drive%20Manual.pdf#page=17)
and the [Mini Disk service manual](https://deramp.com/downloads/altair/hardware/foley_8800b_computer/8800bdm-sm.pdf#page=146).
The first high data bit is D7 of the first byte. Tests exercise early
[88-DCDD recordings](https://deramp.com/downloads/mfe_archive/010-S100%20Computers%20and%20Boards/00-MITS/30-Disk%20Storage%20Devices/20-88-DCDD%208%20inch%20Floppy%20System/Other%20Manual%20Scans/Altair%2088-DCDD%20Disk%20Drive%20System.pdf#page=13)
and the [revised write delay](https://deramp.com/downloads/altair/hardware/8_inch_floppy/New%20Controller%20Timing%20%281978%29/Notice%20from%20MITS.pdf#page=2).
New writes target D7 at 448 µs on 8-inch disks and 1,152 µs on Mini Disks,
relative to each sector hole at nominal speed. Tests compare every frame
after changing spindle speed and repeat filesystem edits on a DSK copy.

The opt-in corpus test reads images from `FATFLOPPY_TEST_IMAGES`.
After a PyInstaller build, run `python packaging/check_bundle.py <path-to-frozen-executable>`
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

FatFloppy is released under the [Unlicense](https://unlicense.org).

## Acknowledgements

- [Greaseweazle](https://github.com/keirf/Greaseweazle) hardware and software by Keir Fraser
- [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) for the GUI framework
- [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) font by JetBrains
