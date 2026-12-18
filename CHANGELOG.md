# Changelog

All notable changes to FatFloppy will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Write complete soft-sector images to blank floppies from the **File**
  menu. Restore 360 KiB PC disks and 29 other FAT12, CP/M and HDOS
  layouts, including mixed-density IMSAI. Verify each track immediately
  and read the entire disk again with progress shown throughout.
- Restore compatible ImageDisk and Teledisk archives with deleted data
  marks. Check both FAT copies and the directory before restoring early
  160 KiB PC DOS and 320 KiB Compaq DOS images with an explicit profile.
- Run read-only **Drive Diagnostics…** to check spindle speed and variation,
  index pulses, write protection, short seeks and optional second-head
  reads. Copy a report or adjust the settings and retry.
- Run the full simulated soft-sector restore suite with
  `FATFLOPPY_FULL_RESTORE=1` to independently decode every written track
  and reopen each disk.
- Capture and write MITS Altair 8-inch 32-sector and 5.25-inch 16-sector
  Mini Disks through Greaseweazle. Save complete 137-byte DSK frames,
  compare two revolutions and verify every track after writing.
- Edit files on verified Altair DOS, Disk BASIC and supported Lifeboat
  and Altair CP/M 2.2 floppies. Check the original before writing changed
  tracks and preserve reserved boot data.
- Choose a timing preset by drive size. New presets cover Sony MP-F53W,
  TEAC FD-35HFN-22 and FD-55 series, Tandon TM100-1/-2, Panasonic JU-475-2
  and Shugart SA800/801 and SA850/851. Test seek timing, head switching
  and writes on simulated 300 and 360 RPM drives.
- Set minimum delays before and after writes while keeping longer board
  delays. Pertec FD400 and Altair 88-MDS presets appear with their matching
  recordings. Optional TG43 controls write current on pin 2 with compatible
  8-inch Altair adapters.
- Try the 8-inch and Mini Disk simulators with
  `python -m tests.simulation.demo --altair` and `--altair-mini`.
- Read and write 40- or 80-track, one- or two-sided Heathkit H17 disks
  with a Greaseweazle. Save recordings as H17Disk with the original
  sector order and volume numbers. Restore complete images to punched
  media with immediate readback and a second verification pass.
- Edit files on verified HDOS and Heath CP/M 2.2 floppies. Check edits
  on a temporary copy before rewriting changed tracks.
- Try HDOS on a simulated Siemens FDD100-5 with
  `python -m tests.simulation.demo --h17`. Replay original Siemens SCP
  captures with the optional H17 flux tests.
- Read North Star 10-sector SSSD, SSDD and DSDD disks through Greaseweazle.
  Inspect the captured sectors, save verified NSI images and edit files on
  supported North Star DOS and CP/M disks.
- Write a complete North Star image to hard-sectored media, including blank
  disks, with Greaseweazle firmware 1.6 or newer. Verify the recorded bytes,
  sync timing and the complete disk before reporting success.
- Try a virtual North Star Horizon disk with `python -m tests.simulation.demo --northstar`.
  The simulator models sector holes, spindle speed and FM/MFM transitions.
- Select a Greaseweazle port, PC drive A/B or Shugart select 0–3. Read
  40-track floppies in an 80-track 5.25" drive with double stepping.
- Adjust drive select, step, settle and motor delays, apply a belt-drive
  preset or the slower Shugart SA400 timing, or set pin 2 high or low.
  Overrides are temporary.
- See live cylinder, head, elapsed time and verification progress. Cancel a
  floppy-to-image copy before publication. Close a disk before swapping it
  or reopen the drive with a known profile.
- Exercise the physical drive path offline with a simulated Greaseweazle
  board, including USB errors, real codecs and a per-layout test suite.

### Changed

- Pin the Greaseweazle client to [623f6d3](https://github.com/keirf/greaseweazle/commit/623f6d369904c60b3ba61ca9a90934d77723bfa4).
- Keep the motor running during consecutive track reads and verified
  write batches. Run USB and filesystem work outside the Qt event loop.

### Fixed

- Require an explicit port when automatic discovery finds several boards,
  including during diagnostics and live disk sessions. Show the destination
  port before confirming a whole-disk write.
- Report a missing IBM track definition before encoding a track.
- Check sector addresses, data marks and bytes after the final seek before
  writing a soft-sector file edit. Stop if the track no longer matches
  the initial scan.
- Show deleted data marks in the sector inspector on the first physical
  read and after verified edits.
- Allow the new head to settle before reading after a side change.
- Clear write permission, timing and pin overrides when the selected port,
  drive or drive size changes.
- Use the verified Altair CP/M BIOS layout when a directory contains an
  allocated entry with a blank name. Show the named files, count the
  unnamed blocks as occupied and keep the volume read-only.
- Recheck hard-sector tracks after seeking, immediately before applying
  file edits. Stop if the captured track differs from the original.
- Keep both HDOS heads during detection, write complete H17 data-volume
  labels and number new double-sided tracks in even and odd order.
- Stop waiting for missing index pulses even if the board keeps sending
  flux data after the first pulse.
- Respect the software sector order on 8-inch CP/M disks, keep the H47
  recording geometry during HDOS detection, and check H37 labels and FAT
  parameters before enabling edits. Filter image-only physical profiles.
- Report serial timeouts, missing index pulses, firmware errors and write
  protection. Stop batches after an unresolved physical write and ask
  before retrying on close.

## [0.3.0] - 2026-12-18

### Added

- Explore the disk map with the mouse or keyboard. Zoom, pan, jump to a
  sector, follow file ownership in either direction and export decoded
  sector data.
- Search filenames, stored file contents and disk sectors with text or hex
  patterns. Follow each part of a match across fragmented files.
- Browse, extract and edit files on verified Altair DOS and Disk BASIC
  images from 8-inch and 5.25-inch MITS disks. Inspect sector chains and
  random file indexes. Preview tokenized BASIC alongside its original bytes.
- Read and write North Star DOS and four North Star CP/M layouts, including
  double-sided Horizon images. Inspect files in controller sector order.
  The North Star DOS text editor restores 256-byte or 512-byte sector
  padding on save. Extraction and the hex viewer retain all stored bytes.
- Choose **Replace from Computer…** on an Altair or North Star image to
  update a binary while keeping its file type. Altair random files and
  North Star DOS BASIC programs require same-size replacements.
- Save pending editor changes to the computer when the disk image has
  changed elsewhere.

### Changed

- Physical drives open read-only by default. Experimental writes check
  geometry, timing, sector metadata and previously read data, then verify
  readback. Use expendable media only. Hardware qualification is pending.
- Show the current image, layout and write status. Reopen ambiguous CP/M
  images with an explicit profile and offer compatible Save As targets.
- Stage image edits and directory operations before updating the source.
  On native Altair and North Star images, reopen the staged copy and
  verify its bytes, filesystem and layout before committing each change.
  Keep damaged or ambiguous disks read-only.
- Check imports for name collisions and report partial transfers.
- Keep filenames visible on smaller screens, follow light and dark themes,
  defer hex rendering and reuse disk map geometry and sector indexes.
  Enable per-sector logging with `FATFLOPPY_LOG_LEVEL=DEBUG`.
- Check the packaged version, plugins, Greaseweazle definitions and
  reference file hashes before assembling a release draft with checksums.

### Fixed

- Detect stale images during open and save. Protect the source image during
  extraction, isolate drag operations and retain file protection flags.
- Preserve symbolic links on Windows when saving through a chain of links
  to a new disk image. Stop the save if the links form a loop.
- Verify conversions before replacing the destination. Refuse conversions
  that would turn missing IMD or TD0 records into ordinary zero-filled sectors.
  Preserve North Star sector order when reopening a raw copy.
- Correct H17 record boundaries, volume numbers and error handling, HDOS
  sector preservation, MITS Mini-Disk boot detection, IMD headers and raw
  sector bounds. Respect nonstandard sector IDs and mixed-density capacity.
- Correct CP/M extents, FAT12 data offsets and CP437 name comparisons.
  Block unsafe changes when FAT copies disagree, directory entries are
  hidden from deletion checks or CP/M allocations conflict.
- Resolve complete CP/M catalog names in the selected user area. An
  overlong or multi-dot name can no longer delete a shorter file.
- Map CP/M and RT-11 allocations to their recorded sectors. Refresh
  highlights after edits and keep keyboard selection in sync with the
  preview and unsaved-changes prompts.
- Package the icon and font in Python wheels. Fall back to the system
  monospace font if the bundled font fails to load.
- Derive the minimum macOS version from the binaries in each app bundle.
- Recognize literal dots and slashes in flat catalogs, prevent invisible
  D81 partitions and open images passed by desktop file associations.

## [0.2.0] - 2026-09-13

### Added
- DEC RT-11 filesystem support (RX01/RX02/RX50 floppy volumes; raw images,
  IMD, and TD0 containers):
  - full read/write with 6.3 RAD50 file names, real RT-11 date words
    (genuine dates on listing, today's date stamped on write), and
    contiguous first-fit allocation with directory segment splitting;
    deleted entries are left in place rather than coalesced, matching real
    RT-11 (only SQUEEZE merges free space)
  - both archival conventions for the same floppy — raw physical sector
    order (the DEC handler interleave) and plain logical block order — are
    auto-resolved by scoring the directory structure under each candidate
    view, on read and write alike, even when the file sizes are identical
  - creating and formatting new blank RT-11 images (INIT-style per-device
    directory-segment defaults)
  - VALIDATE-style filesystem check walking the directory segment chain
    (overlapping runs, device overruns, cyclic or broken chains)
  - verified file-content-exact against an independent extractor across a
    234-file local corpus of real DEC distribution media (V03B through
    V5.4B), with zero regressions elsewhere in the real-image corpus
- Teledisk TD0 container driver (read-only): both normal and
  "advanced"-compressed TD0 archives open transparently; any filesystem
  auto-detected inside (FAT12, CP/M, and others) is browsable without any
  manual format selection. Byte-exact sector data verified against an
  independent Greaseweazle-decoded IMD twin across a 19-image public-domain
  corpus (zero mismatches).
- Apollo AEGIS native floppy support (read-only):
  - browsing and extraction of SR9-era AEGIS boot/utility floppies: the
    volume's real directory tree (PV/LV labels, VTOC, file maps) with the
    genuine Apollo timestamps and object types; managed objects
    (text/record/hdru) read back with their 32-byte storage headers
    stripped, the same view AEGIS itself presents
  - filesystem check reconciling block ownership (labels, BAT, VTOC, index
    blocks, directory and file pages) against the volume's BAT bitmap
    (clean volumes reconcile perfectly)
  - entries with missing VTOCEs or out-of-range file maps are flagged
    damaged and read back with holes zero-filled instead of failing the
    volume
  - SR10-or-later volumes (a different VTOCE layout) are recognized but
    deliberately never claimed, so they cannot be misread
- Apollo DOMAIN wbak backup floppy support (read-only):
  - Apollo floppy image driver for the 77x2x8x1024 physical-volume container
    (`.img`, exactly 1,261,568 bytes with the `APOLLO` signature)
  - wbak "tape-on-floppy" stream parser covering all four layers of the format
    (segment framing, ANSI X3.27 labels, backup blocks, object records), with
    recovery of the wbak writer's pathologies on real media (stale sectors,
    absorbed/lost middle segments, drop-on-miss) -- damaged files read back
    with holes zero-filled and are flagged, files cut by end-of-volume are
    flagged partial
  - read-only filesystem presenting each backup tree as a directory hierarchy
    with the genuine Apollo timestamps
  - cross-volume reassembly of split backup sets: extracting a file cut at
    end-of-volume prompts to open the next volume image and stitches the
    pieces together (wrong-volume picks are detected and re-prompted;
    N-volume chains prompt once per missing volume; declining, dragging the
    file out to the host, or extracting from physical media all yield the
    available prefix without prompting)
- Commodore CBM DOS support:
  - D64/D71/D81 image driver (1541/1571/1581 variable-zone geometry derived
    from the exact file size), including the trailing error-byte D64/D71
    variants (preserved verbatim on write) and 42-track D64 images (read-only)
  - CBM DOS filesystem with full read/write: PETSCII file names, c1541-style
    type suffixes (`,p` `,s` `,u` `,r:<len>`), scratch-and-replace rewrites,
    and REL files with side sectors (plus super side sectors on the 1581)
  - 1581 (D81) partitions browsable and creatable as sub-directories
    (`NAME,<sectors>`)
  - VALIDATE-style filesystem check reconciling the BAM against the directory
  - Format profiles, detection, and formatting of new blank D64/D71/D81 images
- 80-track double-sided H37 HDOS format profile (`hdos_5.25_400k_dssd`), so
  raw 400KB 80x2x10x256 HDOS dumps are detected and writable.
- Detection and reading of many additional vintage CP/M and DOS layouts:
  - Heath/Zenith H17 hard-sectored CP/M (4:1 software sector skew)
  - CP/M disks with no shipped DPB profile (e.g. Zenith Z-100, Kaypro II, IMSAI)
  - CP/M disks whose unused directory slots are 0x00-filled instead of 0xE5
  - No-BPB FAT12 (DOS 1.x and early OEM disks identified by media descriptor)
  - DEC Rainbow (RX50) MS-DOS FAT12 with its 2:1 interleave and reserved tracks
  - 86-DOS (Seattle Computer Products) no-BPB FAT12 with two reserved tracks
  - MITS Altair 8" CP/M with non-standard DPBs, and 5.25" minifloppy CP/M
- Content-based driver auto-detection: the right driver is chosen by validating
  the file's contents (in priority order, raw IMG last) rather than trusting the
  file extension, so images open even with a wrong or ambiguous extension.
- Creating and formatting new images for the added format profiles (DEC Rainbow,
  MITS Altair 8"/mini, 5.25" CP/M).
- "Detected Format" panel in the Disk Information dock showing the container
  driver and the matched format profile (or that the layout was inferred).
- Opt-in regression sweep over a real disk-image corpus
  (set `FATFLOPPY_TEST_IMAGES`); the CBM and detection changes were verified
  against it with zero regressions in per-file content hashes.

- The file viewer now loads BOTH the text and hex views on every open; the
  text-vs-binary guess only decides which tab is raised, so a wrong guess
  just means switching tabs. Binary files get a read-only text view that
  can never be saved back.
- Apollo wbak objects whose NAME record was clipped on the medium are now
  recovered when provable (the surviving name remnant is matched against
  the adjacent file record's UID); unprovable cases keep the faithful `?`
  placeholder. Recovers names the original reference extractor cannot.
- Files cut at end-of-volume (PARTIAL) or damaged on the medium (DMG) are
  now color-coded in the file browser with explanatory tooltips.
- wbak entries whose size field was destroyed on the medium (overwritten by
  text debris) now report their actual recoverable size instead of the
  garbage value; the raw declared size stays available in the entry details.
- The wbak "insert next volume" prompt now names exactly what it needs —
  backup tree, sequence, section, and set uid — using the same wording as
  the wrong-volume rejection message.

### Fixed
- Raw RX01 disk images are no longer misdetected as FAT12: directory-entry
  scoring now requires plausible 8.3 entries (DEC's EBCDIC label track no
  longer counts), and uniform-fill FAT candidates are rejected during no-BPB
  boot-sector synthesis.
- Auto-detection no longer claims a filesystem below that filesystem's own
  validity threshold (the global claim floor masked self-invalid matches and
  could shadow a valid lower-scoring candidate).
- Plain text files (e.g. archived directory listings) are no longer claimed
  as CP/M volumes by DPB inference; trailing NUL padding from block-padded
  transfers is tolerated, and the scan is skipped on physical media.
- The file browser refreshes automatically after attaching the next volume
  of a split Apollo wbak backup set.
- Apollo AEGIS volumes that are recognized but structurally damaged now
  report the damage in the disk information panel instead of browsing as
  silently empty.
- Replacing an RT-11 file now allocates the new copy before freeing the old
  one (authentic .ENTER ordering), so an interrupted write can no longer
  leave the directory pointing at partially overwritten data; replacing a
  file on a nearly full volume may now require deleting it first, exactly
  like real RT-11.
- Detection over-claiming: HDOS and inferred-DPB CP/M no longer claim disks of
  other formats (detection is now gated on plausible geometry and directory
  contents), and the new drivers cannot shadow existing ones — all verified
  with zero content-level regressions across the real-image corpus.
- Filename handling throughout: import/export naming bugs across the GUI and
  filesystems (FAT 8.3 mangling applied to non-FAT disks, export names losing
  path-separator prefixes, CP/M extension-less files being undeletable,
  mis-normalized import paths).
- GUI robustness: crashes and wrong displays around read-only filesystems,
  dialogs on worker threads, and the space/usage panel.
- Write-path correctness on MITS Altair minifloppies and CP/M disks with
  all-zero directory slots, plus broad safety/correctness hardening across
  physical-disk access, image parsing, write ordering, and hostile-input
  handling (audit remediation, Groups 1-10).

### Changed
- `open_disk` now defaults to content-based `auto` driver detection.
- CP/M and HDOS reject invalid or over-length filenames on write instead of
  silently truncating, and CP/M user numbers are bounded to 0-15 on write
  (lookups stay lenient so existing on-disk oddities remain addressable).
- FAT12 rejects the punctuation MS-DOS forbids in 8.3 short names
  (`, ; = [ ] +`) on write, and import suggestions replace those characters
  with `_`. Directory entries already carrying them (only writable by
  non-DOS tools) are now skipped on listing like other invalid entries;
  verified with zero impact across the real-image corpus.
- Import and export naming is delegated to per-filesystem policies: each
  filesystem suggests valid, de-duplicated import names (FAT/CP/M 8.3 with
  `~NN`; HDOS letter-first 8.3 with digit suffixes; CBM 16-character PETSCII
  with `-NN`; RT-11 6.3 RAD50 with digit suffixes) and sanitizes export
  names for the host.
- HDOS rejects filenames outside the real HDOS charset on write (letter
  first, then letters and digits, for both name and extension); lookups stay
  lenient so existing on-disk oddities remain addressable.

## [0.1.1] - 2026-06-10

### Added
- Windows installer and portable ZIP builds
- Linux AppImage builds (x86_64)

### Fixed
- File operations on CP/M and HDOS filesystems failing on Windows due to path separator issues
- Toolbar overflow menu appearing on Windows instead of showing buttons directly
- Platform-specific font sizing for consistent appearance across macOS, Windows, and Linux

## [0.1.0] - 2026-01-22

### Added
- Initial release
- FAT12 filesystem support with complete file operations
- CP/M filesystem support with complete file operations
- HDOS filesystem support with complete file operations
- IMG (raw image) format support
- IMD (ImageDisk) format support
- H17 (Heath) format support
- MITS DSK format support
- Greaseweazle physical disk support
- PyQt6-based GUI with file browser
- Disk sector map visualization
- Drag-and-drop file operations
- Automatic format detection
- Text and hex file viewers

### Known Issues
- No progress indicators for long operations

[0.3.0]: https://github.com/briskspirit/FatFloppy/releases/tag/v0.3.0
[0.2.0]: https://github.com/briskspirit/FatFloppy/releases/tag/v0.2.0
[0.1.1]: https://github.com/briskspirit/FatFloppy/releases/tag/v0.1.1
[0.1.0]: https://github.com/briskspirit/FatFloppy/releases/tag/v0.1.0
