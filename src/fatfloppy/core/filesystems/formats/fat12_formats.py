from dataclasses import replace

from ...format_profile import FormatProfile
from ...physical_format import PhysicalFormat, TrackFormat
from ...physical_formats_library import (
    create_8inch_dsdd_base,
    create_8inch_dssd_base,
    create_8inch_ssdd_base,
    create_8inch_sssd_base,
    create_35_dsdd_base,
    create_35_dsed_base,
    create_35_dshd_base,
    create_35_ssdd_base,
    create_525_dsdd_base,
    create_525_dshd_base,
    create_525_ssdd_base,
)
from ..fat12_fs import FATVolumeInfo

MEDIA_DESCRIPTOR_HD_35 = 0xF0
MEDIA_DESCRIPTOR_DD_35 = 0xF9
MEDIA_DESCRIPTOR_DD_525_360K = 0xFD
MEDIA_DESCRIPTOR_DD_525_180K = 0xFC
MEDIA_DESCRIPTOR_DD_525_160K = 0xFE
MEDIA_DESCRIPTOR_DD_525_320K = 0xFF
MEDIA_DESCRIPTOR_HD_525 = 0xF9
MEDIA_DESCRIPTOR_8INCH_SD_SS = 0xFE
MEDIA_DESCRIPTOR_8INCH_SD_DS = 0xFD
MEDIA_DESCRIPTOR_8INCH_DD = 0xFE
MEDIA_DESCRIPTOR_8INCH_DD_630K = 0xFE

BYTES_PER_SECTOR_128 = 128
BYTES_PER_SECTOR_256 = 256
BYTES_PER_SECTOR_512 = 512
BYTES_PER_SECTOR_1024 = 1024

CYLINDERS_35_STANDARD = 80
CYLINDERS_35_EXTENDED = 82
CYLINDERS_525_DD = 40
CYLINDERS_525_HD = 80
CYLINDERS_8INCH = 77

INTERLEAVE_2 = 2


FAT12_FORMATS: dict[str, FormatProfile] = {}

pf_144 = create_35_dshd_base(sectors_per_track=18)
FAT12_FORMATS["ibm_3.5_1.44m"] = FormatProfile(
    name="ibm_3.5_1.44m",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" HD 1.44MB (80 tracks, 2 heads, 18 sectors)',
    physical_format=pf_144,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=18,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=2880,
        media_descriptor=MEDIA_DESCRIPTOR_HD_35,
        root_entries=224,
        sectors_per_fat=9,
        sectors_per_cluster=1,
    ),
)

pf_720 = create_35_dsdd_base(sectors_per_track=9)
FAT12_FORMATS["ibm_3.5_720k"] = FormatProfile(
    name="ibm_3.5_720k",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" DD 720KB (80 tracks, 2 heads, 9 sectors)',
    physical_format=pf_720,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=9,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=1440,
        media_descriptor=MEDIA_DESCRIPTOR_DD_35,
        root_entries=112,
        sectors_per_fat=3,
        sectors_per_cluster=2,
    ),
)

pf_35_320 = create_35_ssdd_base(sectors_per_track=8)
FAT12_FORMATS["ibm_3.5_320k"] = FormatProfile(
    name="ibm_3.5_320k",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" DD 320KB (80 tracks, 1 head, 8 sectors)',
    physical_format=pf_35_320,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=8,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=1,
        total_sectors=640,
        media_descriptor=MEDIA_DESCRIPTOR_DD_525_320K,
        root_entries=112,
        sectors_per_fat=1,
        sectors_per_cluster=2,
    ),
)

pf_35_360 = create_35_ssdd_base(sectors_per_track=9)
FAT12_FORMATS["ibm_3.5_360k"] = FormatProfile(
    name="ibm_3.5_360k",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" DD 360KB (80 tracks, 1 head, 9 sectors)',
    physical_format=pf_35_360,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=9,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=1,
        total_sectors=720,
        media_descriptor=MEDIA_DESCRIPTOR_DD_525_180K,
        root_entries=112,
        sectors_per_fat=2,
        sectors_per_cluster=2,
    ),
)

pf_35_640 = create_35_dsdd_base(sectors_per_track=8)
FAT12_FORMATS["ibm_3.5_640k"] = FormatProfile(
    name="ibm_3.5_640k",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" DD 640KB (80 tracks, 2 heads, 8 sectors)',
    physical_format=pf_35_640,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=8,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=1280,
        media_descriptor=MEDIA_DESCRIPTOR_DD_525_320K,
        root_entries=112,
        sectors_per_fat=2,
        sectors_per_cluster=2,
    ),
)

pf_35_800 = create_35_dsdd_base(sectors_per_track=10)
FAT12_FORMATS["ibm_3.5_800k"] = FormatProfile(
    name="ibm_3.5_800k",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" DD 800KB (80 tracks, 2 heads, 10 sectors)',
    physical_format=pf_35_800,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=10,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=1600,
        media_descriptor=MEDIA_DESCRIPTOR_DD_35,
        root_entries=112,
        sectors_per_fat=3,
        sectors_per_cluster=2,
    ),
)

pf_35_168 = create_35_dshd_base(sectors_per_track=21)
pf_35_168.track_formats = [replace(pf_35_168.track_formats[0], interleave=INTERLEAVE_2)]
FAT12_FORMATS["ibm_3.5_1.68m"] = FormatProfile(
    name="ibm_3.5_1.68m",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" HD 1.68MB (80 tracks, 2 heads, 21 sectors)',
    physical_format=pf_35_168,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=21,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=3360,
        media_descriptor=MEDIA_DESCRIPTOR_HD_35,
        root_entries=16,
        sectors_per_fat=5,
        sectors_per_cluster=2,
    ),
)

pf_35_172 = create_35_dshd_base(sectors_per_track=21, cylinders=CYLINDERS_35_EXTENDED)
pf_35_172.track_formats = [replace(pf_35_172.track_formats[0], interleave=INTERLEAVE_2)]
FAT12_FORMATS["ibm_3.5_1.72m"] = FormatProfile(
    name="ibm_3.5_1.72m",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" HD 1.72MB (82 tracks, 2 heads, 21 sectors)',
    physical_format=pf_35_172,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=21,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=3444,
        media_descriptor=MEDIA_DESCRIPTOR_HD_35,
        root_entries=16,
        sectors_per_fat=6,
        sectors_per_cluster=2,
    ),
)

pf_288 = create_35_dsed_base(sectors_per_track=36)
FAT12_FORMATS["ibm_3.5_2.88m"] = FormatProfile(
    name="ibm_3.5_2.88m",
    ibm_soft_sectored=True,
    media_sizes=("3.5",),
    description='3.5" ED 2.88MB (80 tracks, 2 heads, 36 sectors)',
    physical_format=pf_288,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=36,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=5760,
        reserved_sectors=2,
        media_descriptor=MEDIA_DESCRIPTOR_HD_35,
        root_entries=224,
        sectors_per_fat=9,
        sectors_per_cluster=2,
    ),
)

pf_525_160 = create_525_ssdd_base(sectors_per_track=8)
FAT12_FORMATS["ibm_5.25_160k"] = FormatProfile(
    name="ibm_5.25_160k",
    ibm_soft_sectored=True,
    media_sizes=("5.25",),
    description='5.25" DD 160KB (40 tracks, 1 head, 8 sectors)',
    physical_format=pf_525_160,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=8,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=1,
        total_sectors=320,
        media_descriptor=MEDIA_DESCRIPTOR_DD_525_160K,
        root_entries=64,
        sectors_per_fat=1,
        sectors_per_cluster=1,
    ),
)

pf_525_180 = create_525_ssdd_base(sectors_per_track=9)
FAT12_FORMATS["ibm_5.25_180k"] = FormatProfile(
    name="ibm_5.25_180k",
    ibm_soft_sectored=True,
    media_sizes=("5.25",),
    description='5.25" DD 180KB (40 tracks, 1 head, 9 sectors)',
    physical_format=pf_525_180,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=9,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=1,
        total_sectors=360,
        media_descriptor=MEDIA_DESCRIPTOR_DD_525_180K,
        root_entries=64,
        sectors_per_fat=2,
        sectors_per_cluster=1,
    ),
)

pf_525_320 = create_525_dsdd_base(sectors_per_track=8)
FAT12_FORMATS["ibm_5.25_320k"] = FormatProfile(
    name="ibm_5.25_320k",
    ibm_soft_sectored=True,
    media_sizes=("5.25",),
    description='5.25" DD 320KB (40 tracks, 2 heads, 8 sectors)',
    physical_format=pf_525_320,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=8,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=640,
        media_descriptor=MEDIA_DESCRIPTOR_DD_525_320K,
        root_entries=112,
        sectors_per_fat=1,
        sectors_per_cluster=2,
    ),
)

pf_525_360 = create_525_dsdd_base(sectors_per_track=9)
FAT12_FORMATS["ibm_5.25_360k"] = FormatProfile(
    name="ibm_5.25_360k",
    ibm_soft_sectored=True,
    media_sizes=("5.25",),
    description='5.25" DD 360KB (40 tracks, 2 heads, 9 sectors)',
    physical_format=pf_525_360,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=9,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=720,
        media_descriptor=MEDIA_DESCRIPTOR_DD_525_360K,
        root_entries=112,
        sectors_per_fat=2,
        sectors_per_cluster=2,
    ),
)

pf_12 = create_525_dshd_base(sectors_per_track=15)
FAT12_FORMATS["ibm_5.25_1.2m"] = FormatProfile(
    name="ibm_5.25_1.2m",
    ibm_soft_sectored=True,
    media_sizes=("5.25",),
    description='5.25" HD 1.2MB (80 tracks, 2 heads, 15 sectors)',
    physical_format=pf_12,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=15,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=2400,
        media_descriptor=MEDIA_DESCRIPTOR_HD_525,
        root_entries=224,
        sectors_per_fat=7,
        sectors_per_cluster=1,
    ),
)

pf_8_250 = create_8inch_sssd_base()
FAT12_FORMATS["ibm_8_250k"] = FormatProfile(
    name="ibm_8_250k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" SD 250KB (77 tracks, 1 head, 26 sectors)',
    physical_format=pf_8_250,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=26,
        bytes_per_sector=BYTES_PER_SECTOR_128,
        num_heads=1,
        total_sectors=2002,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_SD_SS,
        root_entries=68,
        sectors_per_fat=6,
        sectors_per_cluster=4,
    ),
)

pf_8_298 = create_8inch_sssd_base(
    sectors_per_track=15, bytes_per_sector=BYTES_PER_SECTOR_256
)
FAT12_FORMATS["ibm_8_298k"] = FormatProfile(
    name="ibm_8_298k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" SD 298KB (77 tracks, 1 head, 15 sectors)',
    physical_format=pf_8_298,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=15,
        bytes_per_sector=BYTES_PER_SECTOR_256,
        num_heads=1,
        total_sectors=1155,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_SD_SS,
        root_entries=56,
        sectors_per_fat=4,
        sectors_per_cluster=2,
    ),
)

pf_8_315 = create_8inch_sssd_base(
    sectors_per_track=8, bytes_per_sector=BYTES_PER_SECTOR_512
)
FAT12_FORMATS["ibm_8_315k"] = FormatProfile(
    name="ibm_8_315k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" SD 315KB (77 tracks, 1 head, 8 sectors)',
    physical_format=pf_8_315,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=8,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=1,
        total_sectors=616,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_SD_SS,
        root_entries=64,
        sectors_per_fat=2,
        sectors_per_cluster=1,
    ),
)

pf_8_500 = create_8inch_dssd_base()
FAT12_FORMATS["ibm_8_500k"] = FormatProfile(
    name="ibm_8_500k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" SD 500KB (77 tracks, 2 heads, 26 sectors)',
    physical_format=pf_8_500,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=26,
        bytes_per_sector=BYTES_PER_SECTOR_128,
        num_heads=2,
        total_sectors=4004,
        reserved_sectors=2,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_SD_DS,
        root_entries=96,
        sectors_per_fat=12,
        sectors_per_cluster=4,
    ),
)

pf_8_590 = create_8inch_dssd_base(
    sectors_per_track=15, bytes_per_sector=BYTES_PER_SECTOR_256
)
FAT12_FORMATS["ibm_8_590k"] = FormatProfile(
    name="ibm_8_590k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" SD 590KB (77 tracks, 2 heads, 15 sectors)',
    physical_format=pf_8_590,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=15,
        bytes_per_sector=BYTES_PER_SECTOR_256,
        num_heads=2,
        total_sectors=2310,
        reserved_sectors=2,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_SD_DS,
        root_entries=96,
        sectors_per_fat=7,
        sectors_per_cluster=2,
    ),
)

pf_8_630 = create_8inch_ssdd_base(
    sectors_per_track=8, bytes_per_sector=BYTES_PER_SECTOR_1024
)
FAT12_FORMATS["ibm_8_630k"] = FormatProfile(
    name="ibm_8_630k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" DD 630KB (77 tracks, 1 head, 8 sectors)',
    physical_format=pf_8_630,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=8,
        bytes_per_sector=BYTES_PER_SECTOR_1024,
        num_heads=1,
        total_sectors=616,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_DD_630K,
        root_entries=96,
        sectors_per_fat=1,
        sectors_per_cluster=1,
    ),
)

pf_8_1025 = create_8inch_dsdd_base()
FAT12_FORMATS["ibm_8_1025k"] = FormatProfile(
    name="ibm_8_1025k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" DD 1MB (77 tracks, 2 heads, 26 sectors)',
    physical_format=pf_8_1025,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=26,
        bytes_per_sector=BYTES_PER_SECTOR_256,
        num_heads=2,
        total_sectors=4004,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_DD,
        root_entries=192,
        sectors_per_fat=6,
        sectors_per_cluster=4,
    ),
)

pf_8_1180 = create_8inch_dsdd_base(
    sectors_per_track=15, bytes_per_sector=BYTES_PER_SECTOR_512
)
FAT12_FORMATS["ibm_8_1180k"] = FormatProfile(
    name="ibm_8_1180k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" DD 1.2MB (77 tracks, 2 heads, 15 sectors)',
    physical_format=pf_8_1180,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=15,
        bytes_per_sector=BYTES_PER_SECTOR_512,
        num_heads=2,
        total_sectors=2310,
        reserved_sectors=2,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_DD,
        root_entries=192,
        sectors_per_fat=4,
        sectors_per_cluster=2,
    ),
)

pf_8_1260 = create_8inch_dsdd_base(
    sectors_per_track=8, bytes_per_sector=BYTES_PER_SECTOR_1024
)
FAT12_FORMATS["ibm_8_1260k"] = FormatProfile(
    name="ibm_8_1260k",
    ibm_soft_sectored=True,
    media_sizes=("8",),
    description='8" DD 1.25MB (77 tracks, 2 heads, 8 sectors)',
    physical_format=pf_8_1260,
    filesystem_config=FATVolumeInfo(
        sectors_per_track=8,
        bytes_per_sector=BYTES_PER_SECTOR_1024,
        num_heads=2,
        total_sectors=1232,
        media_descriptor=MEDIA_DESCRIPTOR_8INCH_DD,
        root_entries=192,
        sectors_per_fat=2,
        sectors_per_cluster=1,
    ),
)

# DEC Rainbow (RX50): 400KB, 80 tracks, 1 side, 10 sectors, 512 bytes. No BPB
# (8085 boot code, media descriptor 0xFA); MS-DOS lays the volume out with a 2:1
# software sector interleave and the first two tracks reserved. The interleave
# lives in the sector translation table so the IMD driver de-interleaves reads;
# the synthesized BPB supplies the no-BPB geometry (reserved=20, spc=1).
# Keep this image-only. Greaseweazle currently uses linear sector IDs and
# interprets interleave as rotational placement, not software translation.
MEDIA_DESCRIPTOR_DEC_RAINBOW = 0xFA
pf_rainbow = PhysicalFormat(
    cylinders=CYLINDERS_525_HD,
    heads=1,
    rpm=300,
    heads_inverted=False,
    bytes_per_sector=BYTES_PER_SECTOR_512,
    track_formats=[
        TrackFormat(
            track_start=0,
            track_end=79,
            head_start=0,
            head_end=0,
            sectors_per_track=10,
            bytes_per_sector=BYTES_PER_SECTOR_512,
            encoding="MFM",
            rate=300,
            interleave=INTERLEAVE_2,
            sector_translation_table=[1, 3, 5, 7, 9, 2, 4, 6, 8, 10],
            iam_present=True,
            gap3_bytes=0,
        )
    ],
)
FAT12_FORMATS["dec_rainbow_400k"] = FormatProfile(
    name="dec_rainbow_400k",
    media_sizes=("5.25",),
    description="DEC Rainbow RX50 400KB MS-DOS (80t/1h/10s/512b, 2:1 interleave)",
    physical_format=pf_rainbow,
    filesystem_config=FATVolumeInfo(
        oem_id="MSDOS2.0",
        bytes_per_sector=BYTES_PER_SECTOR_512,
        sectors_per_cluster=1,
        reserved_sectors=20,
        num_fats=2,
        root_entries=96,
        total_sectors=800,
        media_descriptor=MEDIA_DESCRIPTOR_DEC_RAINBOW,
        sectors_per_fat=3,
        sectors_per_track=10,
        num_heads=1,
    ),
)
