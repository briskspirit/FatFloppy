"""Synthetic MITS Disk BASIC SAVE records, independent of the disk reader."""

import struct

import pytest

from fatfloppy.core.altair_basic import basic_listing


def _program(*lines: tuple[int, bytes]) -> bytes:
    # FF is the file marker. The first line begins at address 0x5101.
    result = bytearray(b"\xff")
    for number, body in lines:
        link = 0x5100 + len(result) + 4 + len(body) + 1
        result += struct.pack("<HH", link, number) + body + b"\x00"
    return bytes(result) + b"\x00\x00"


def test_lines_functions_and_embedded_zero_operands():
    save = _program(
        (0, b'\x85 "BUS";B$'),
        (10, b'\x8b \xff\x81(B$,\x12)\xf0"S" \xcf \x0e\x00\x01 :\xa2 \x90'),
        (256, b"\x91 \xff\x92(B$):\x89 \x0e\x00\x00"),
    )
    assert basic_listing(save + b"@@@\x00\x00") == (
        '0 INPUT "BUS";B$\n'
        '10 IF LEFT$(B$,1)="S" THEN 256 ELSE STOP\n'
        "256 PRINT LEN(B$):GOTO 0"
    )


def test_data_strings_and_rem_keep_literal_bytes():
    save = _program(
        (1, b'\x84 "T:\x91",\x12:\x91 "A\x07B"'),
        (2, b"\x8f TEXT:\x8f\xdb \x1c\xff"),
        (3, b"\x91:\x8f\xdb example:\x91"),
        (4, b"\x91\n\t\x0f\xff"),
    )
    assert basic_listing(save) == (
        '1 DATA "T:\\x91",\\x12:PRINT "A\\x07B"\n'
        "2 REM TEXT:\\x8f\\xdb \\x1c\\xff\n"
        "3 PRINT' example:\\x91\n"
        "4 PRINT\n\t255"
    )


def test_signed_unsigned_and_microsoft_binary_numbers():
    save = _program(
        (1, b"\x91 \x1a,\x0f\x00,\x1c\x00\x80,\x0b\x08\x00,\x0c\xff\xff"),
        (2, b"\x91 \x1d\x00\x00\xc0\x81,\x1d\xcd\xcc\x4c\x7d"),
        (3, b"\x91 \x1f" + bytes.fromhex("4e c2 96 68 da 0f 49 82")),
        (4, b"\x91 \x1d" + bytes(4) + b",\x1f" + bytes(8)),
        (5, b"\x91 \x1d\x00\x00\x00\x81,\x1f" + bytes(7) + b"\x77"),
    )
    assert basic_listing(save) == (
        "1 PRINT 9,0,-32768,&O10,&HFFFF\n"
        "2 PRINT -1.5,0.1\n"
        "3 PRINT 3.1415926#\n"
        "4 PRINT 0!,0#\n"
        "5 PRINT 1!,9.765625D-4"
    )


def test_disk_and_timesharing_tokens():
    save = _program(
        (100, b"\xbe \x11:\x91 \xff\xae(\x11)"),
        (110, b"\xb9 #\x12:\x91 \xff\xb5(\x12):\xba #\x12"),
    )
    assert basic_listing(save) == (
        "100 MOUNT 0:PRINT DSKF(0)\n110 LOCK #1:PRINT FMODE(1):UNLOCK #1"
    )


def test_inconsistent_load_address_or_truncated_tail_hides_entire_listing():
    save = _program((10, b"\x91"), (20, b"\x81"))
    for end in range(len(save)):
        assert basic_listing(save[:end]) is None
    damaged = bytearray(save)
    damaged[7] += 1  # next-line address in the second record
    assert basic_listing(bytes(damaged)) is None


@pytest.mark.parametrize(
    "bad",
    [
        b"10 PRINT 1",
        b"\xff\x00\x00",
        b"\xff\x01\x00\x01\x00\x91\x00\x00\x00",
        b"\xff\xff\xff\x01\x00\x91\x00\x00\x00",
        b"\xff\xff\xff\x01\x00\x1f\x00",
        _program((10, b"")),
        _program((10, b"ORDINARY TEXT")),
        _program((10, b"\x91"), (10, b"\x81")),
        _program((65530, b"\x90")),
        _program((10, b"\x91")) + b"junk",
        pytest.param(_program((10, b"\x91")) + bytes(65536), id="oversized-padding"),
        _program((10, b"\xff\x01")),
        _program((10, b"\xb2")),
        _program((10, b"\x10")),
    ],
)
def test_unrecognized_files_and_dialect_gaps_fall_back_to_raw(bad):
    assert basic_listing(bad) is None
