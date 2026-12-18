"""Plain-text previews of tokenized MITS Altair Disk BASIC programs.

The Altair BASIC 4.1 Reference Manual (July 1977), pp. 10–12, 39–40
and 55, describes the numbers and binary SAVE marker. Token assignments
were checked against the interpreter keyword tables on the 4.0, 4.1,
5.0, 300-5-C/F and Timesharing BASIC disks in the DeRamp archive.
This is a listing for reading. Always extract the original file bytes.
"""

import struct
from decimal import Decimal, localcontext
from typing import Optional


def _tokens(start: int, words: str) -> dict[int, str]:
    return dict(enumerate(words.split(), start))


# Keep gaps in the token space. Other Microsoft dialects reuse those codes.
_KEYWORDS = {
    **_tokens(
        0x81,
        "END FOR NEXT DATA INPUT DIM READ LET GOTO RUN IF RESTORE GOSUB RETURN REM",
    ),
    **_tokens(
        0x90,
        "STOP PRINT CLEAR LIST NEW ON NULL WAIT DEF POKE CONT CSAVE CLOAD OUT LPRINT LLIST",
    ),
    **_tokens(
        0xA0,
        "CONSOLE WIDTH ELSE TRON TROFF SWAP ERASE EDIT ERROR RESUME DELETE AUTO RENUM DEFSTR DEFINT DEFSNG",
    ),
    **_tokens(0xB0, "DEFDBL LINE"),
    **_tokens(0xB9, "LOCK UNLOCK"),
    **_tokens(0xBC, "DSKO$ UNLOAD MOUNT OPEN"),
    **_tokens(
        0xC0, "FIELD GET PUT CLOSE LOAD MERGE FILES NAME KILL LSET RSET SAVE DSKINI"
    ),
    **_tokens(0xCE, "TO THEN TAB( STEP USR FN SPC( NOT ERL ERR STRING$ USING INSTR"),
    0xDC: "VARPTR",
    **_tokens(0xEF, "> = < + - * / ^ AND OR XOR EQV IMP MOD \\"),
}
_FUNCTIONS = {
    **_tokens(
        0x81, "LEFT$ RIGHT$ MID$ SGN INT ABS SQR RND SIN LOG EXP COS TAN ATN FRE"
    ),
    **_tokens(
        0x90,
        "INP POS LEN STR$ VAL ASC CHR$ PEEK SPACE$ OCT$ HEX$ LPOS CINT CSNG CDBL FIX",
    ),
    **_tokens(0xAA, "DSKI$ CVI CVS CVD DSKF EOF LOC LOF MKI$ MKS$ MKD$ FMODE PMODE"),
}


def _float_literal(raw: bytes) -> str:
    """Microsoft binary format, little-endian mantissa and excess-128 exponent."""
    double = len(raw) == 8
    exponent = raw[-1]
    if not exponent:
        return "0#" if double else "0!"

    # The sign bit replaces the leading 1 in a 24- or 56-bit significand.
    # Round for display without routing the 56-bit format through IEEE double.
    bits = (len(raw) - 1) * 8
    mantissa = int.from_bytes(raw[:-1], "little") | (1 << (bits - 1))
    if raw[-2] & 0x80:
        mantissa = -mantissa
    shift = exponent - 128 - bits
    with localcontext() as ctx:
        ctx.prec = 16 if double else 7
        value = Decimal(mantissa << max(0, shift)) / (1 << max(0, -shift))
        value = value.normalize()
        if not -2 <= value.adjusted() < ctx.prec:
            return format(value, "E").replace("E", "D" if double else "E")
        text = format(value, "f")
        if double:
            return text + "#"
        return text if "." in text else text + "!"


def _line(data: bytes, pos: int) -> tuple[str, int, bool]:
    parts = []
    has_token = False
    quoted = remark = literal_data = False
    while True:
        code = data[pos]
        pos += 1
        if code == 0:
            return "".join(parts), pos, has_token

        if not remark:
            if code == ord('"'):
                quoted = not quoted
            elif code == ord(":") and not quoted:
                literal_data = False
                # The tokenizer inserts a colon before ELSE and apostrophe comments.
                if data.startswith(b"\xa2", pos):
                    continue
                if data.startswith(b"\x8f\xdb", pos):
                    parts.append("'")
                    has_token = True
                    remark = True
                    pos += 2
                    continue

        if code in (9, 10) or 32 <= code < 127:
            parts.append(chr(code))
        elif quoted or remark or literal_data:
            parts.append(f"\\x{code:02x}")
        elif code == 0xFF:
            parts.append(_FUNCTIONS[data[pos]])
            has_token = True
            pos += 1
        elif code >= 0x80:
            parts.append(_KEYWORDS[code])
            has_token = True
            remark = code == 0x8F
            literal_data = code == 0x84
        elif 0x11 <= code <= 0x1A:
            parts.append(str(code - 0x11))
        elif code == 0x0F:
            parts.append(str(data[pos]))
            pos += 1
        elif code in (0x0B, 0x0C, 0x0E, 0x1C):
            # Octal, hexadecimal and line references are unsigned.
            value = struct.unpack_from("<h" if code == 0x1C else "<H", data, pos)[0]
            pos += 2
            if code == 0x0B:
                parts.append(f"&O{value:o}")
            elif code == 0x0C:
                parts.append(f"&H{value:X}")
            else:
                parts.append(str(value))
        elif code in (0x1D, 0x1F):
            end = pos + (4 if code == 0x1D else 8)
            if end > len(data):
                raise ValueError("Truncated numeric constant")
            parts.append(_float_literal(data[pos:end]))
            pos = end
        else:
            raise ValueError("Unknown BASIC token")


def basic_listing(data: bytes) -> Optional[str]:
    """Return a complete listing, or None for non-programs and damaged saves."""
    if not data.startswith(b"\xff") or len(data) > 65536:
        return None
    lines = []
    pos = 1
    previous = -1
    base = None
    tokenized = False
    try:
        while True:
            link = struct.unpack_from("<H", data, pos)[0]
            if link == 0:
                # MITS accounting disks also have '@' fill after the end link.
                if not tokenized or data[pos + 2 :].strip(b"\x00@"):
                    return None
                return "\n".join(lines)
            number = struct.unpack_from("<H", data, pos + 2)[0]
            if not previous < number <= 65529:
                return None
            body, pos, has_token = _line(data, pos + 4)
            tokenized |= has_token
            # Links are absolute RAM addresses. Every line must imply the same
            # load address. Numeric tokens can contain embedded zero bytes.
            if base is None:
                base = link - pos
            if base < 0 or link == 0xFFFF or link != base + pos or not body:
                return None
            lines.append(f"{number} {body}")
            previous = number
    except (IndexError, KeyError, ValueError, struct.error):
        # Incomplete operand or invalid token. The caller can still show hex.
        return None
