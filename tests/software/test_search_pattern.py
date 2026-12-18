"""Single-buffer byte matching with fixed offsets and overlapping results."""

import random
from itertools import islice

import pytest

from fatfloppy.core.search_pattern import compile_pattern


def test_ascii_literals_preserve_whitespace_and_do_not_interpret_wildcards():
    assert list(compile_pattern("aaa").finditer(b"aaaaA")) == [0, 1]
    assert list(compile_pattern(" ").finditer(b"  ")) == [0, 1]
    assert list(compile_pattern("??").finditer(b"???!!")) == [0, 1]
    folded = compile_pattern("AbA", match_case=False)
    assert folded.size == 3
    assert list(folded.finditer(b"xABaBa")) == [1, 3]
    assert list(folded.finditer(b"AB")) == []


def test_cp437_folds_encoded_letter_pairs_without_changing_byte_offsets():
    data = b"\x90\x99\x9a\x82\x94\x81"  # ÉÖÜéöü
    assert list(compile_pattern("éöü", "CP437").finditer(data)) == [3]
    folded = compile_pattern("éöü", "CP437", match_case=False)
    assert folded.size == 3
    assert list(folded.finditer(data)) == [0, 3]
    sharp_s = compile_pattern("ß", "CP437", match_case=False)
    assert list(sharp_s.finditer(b"SS\xe1ss")) == [2]


def test_petscii_uses_shifted_letters_and_the_project_display_escapes():
    data = b"AZ\xc1\xdaaz"
    assert list(compile_pattern("az", "PETSCII").finditer(data)) == [2]
    folded = compile_pattern("Az", "PETSCII", match_case=False)
    assert list(folded.finditer(data)) == [0, 2]
    symbols = compile_pattern("£↑←~0d~a0", "PETSCII")
    assert symbols.size == 5
    assert list(symbols.finditer(b"x\x5c\x5e\x5f\x0d\xa0")) == [1]


@pytest.mark.parametrize("query", ["ff??Ff", " FF ?? ff ", "ff??\tFF\n"])
def test_hex_wildcard_matches_all_bytes_including_newlines_and_overlaps(query):
    pattern = compile_pattern(query, "Hex")
    assert pattern.size == 3
    data = b"\xff\n\xff\x00\xff\xff\xff"
    assert list(pattern.finditer(data)) == [0, 2, 4]


def test_exact_hex_never_case_folds_binary_data():
    pattern = compile_pattern("41 00 41", "Hex", match_case=False)
    assert list(pattern.finditer(b"a\x00A\x00A\x00A")) == [2, 4]


@pytest.mark.parametrize(
    "query,encoding",
    [
        ("", "ASCII"),
        ("É", "ASCII"),
        ("🚀", "CP437"),
        ("~F0", "PETSCII"),
        ("~1", "PETSCII"),
        ("hello", "UTF-8"),
    ],
)
def test_invalid_text_is_rejected_without_lossy_conversion(query, encoding):
    with pytest.raises(ValueError):
        compile_pattern(query, encoding)


@pytest.mark.parametrize(
    "query",
    ["", "  ", "a", "a b", "0xFF", "abc", "?F", "F?", "???", "-1", "１２", "GG"],
)
def test_invalid_hex_rejects_partial_bytes_and_non_hex_digits(query):
    with pytest.raises(ValueError, match="hex"):
        compile_pattern(query, "Hex")


@pytest.mark.parametrize(
    "encoding,unit",
    [("ASCII", "a"), ("CP437", "é"), ("PETSCII", "~0d"), ("Hex", "FF ")],
)
def test_size_limit_counts_encoded_bytes(encoding, unit):
    assert compile_pattern(unit * 1024, encoding).size == 1024
    with pytest.raises(ValueError, match="1024"):
        compile_pattern(unit * 1025, encoding)


def test_long_wildcard_runs_are_lazy_and_do_not_recheck_each_candidate():
    zeros = bytes(256 * 1024)
    all_bytes = compile_pattern("??" * 1024, "Hex")
    assert list(islice(all_bytes.finditer(zeros), 3)) == [0, 1, 2]
    missing_last = compile_pattern("??" * 1023 + "FF", "Hex")
    assert list(missing_last.finditer(zeros)) == []
    assert list(missing_last.finditer(bytes(1023) + b"\xff")) == [0]


def test_random_hex_matches_reference_across_word_boundaries():
    rng = random.Random(753)
    for size in (1, 2, 5, 31, 63, 64, 65, 127, 1024):
        data = bytes(rng.randrange(4) for _ in range(size + 100))
        values = [b if rng.randrange(3) == 0 else None for b in data[23 : 23 + size]]
        query = "".join("??" if v is None else f"{v:02X}" for v in values)
        expected = [
            start
            for start in range(len(data) - size + 1)
            if all(v is None or data[start + i] == v for i, v in enumerate(values))
        ]
        assert list(compile_pattern(query, "Hex").finditer(data)) == expected
