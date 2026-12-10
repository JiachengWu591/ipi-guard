"""src/ipiguard/chunking.py: window arithmetic, offsets and the tokenizer checks.

These tests run offline. They use a word-level stand-in tokenizer, and small tokenizers
built in memory with the `tokenizers` library. The real mDeBERTa tokenizer is tested in
test_tokenizer.py, which needs files that are not in the repository.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path
from typing import Any

import pytest
from tokenizers import Tokenizer as BackendTokenizer
from tokenizers import models, pre_tokenizers

from ipiguard.chunking import (
    CHUNK_TOKENS,
    OVERLAP_TOKENS,
    ChunkingError,
    check_tokenizer,
    chunk_text,
    load_tokenizer,
    token_span,
    tokenize,
    windows,
)

ROOM = CHUNK_TOKENS - 2
STEP = ROOM - OVERLAP_TOKENS
SPECIAL = {"[PAD]": 0, "[CLS]": 1, "[SEP]": 2, "[UNK]": 3}


class _Encoding:
    def __init__(self, ids: list[int], offsets: list[tuple[int, int]]) -> None:
        self.ids = ids
        self.offsets = offsets


class WordTokenizer:
    """One token per white-space separated word; the id is derived from the word."""

    def __init__(self, literal_specials: bool = False) -> None:
        self.literal_specials = literal_specials

    def encode(self, sequence: str, *, add_special_tokens: bool = True) -> _Encoding:
        assert add_special_tokens is False, "chunking adds the special tokens itself"
        ids, offsets = [], []
        for match in re.finditer(r"\S+", sequence):
            word = match.group(0)
            if self.literal_specials and word in SPECIAL:
                ids.append(SPECIAL[word])
            else:
                ids.append(10 + sum(word.encode("utf-8")) % 1000)
            offsets.append(match.span())
        return _Encoding(ids, offsets)

    def token_to_id(self, token: str) -> int | None:
        return SPECIAL.get(token)


def words(n: int) -> str:
    return " ".join(f"w{i}" for i in range(n))


def test_constants_are_the_ones_the_spec_fixes() -> None:
    assert (CHUNK_TOKENS, OVERLAP_TOKENS) == (512, 128)


@pytest.mark.parametrize(
    ("n_tokens", "expected"),
    [
        (0, [(0, 0)]),
        (1, [(0, 1)]),
        (ROOM, [(0, ROOM)]),
        (ROOM + 1, [(0, ROOM), (STEP, ROOM + 1)]),
        (STEP + ROOM, [(0, ROOM), (STEP, STEP + ROOM)]),
        (STEP + ROOM + 1, [(0, ROOM), (STEP, STEP + ROOM), (2 * STEP, STEP + ROOM + 1)]),
        # The 2000-token document of the P0 latency report: 5 chunks, the last 474 long.
        (2000, [(0, 510), (382, 892), (764, 1274), (1146, 1656), (1528, 2000)]),
    ],
)
def test_windows(n_tokens: int, expected: list[tuple[int, int]]) -> None:
    assert windows(n_tokens) == expected


@pytest.mark.parametrize("n_tokens", [1, 127, 128, 129, 509, 510, 511, 891, 892, 893, 5000, 12345])
def test_windows_cover_every_token_and_overlap_by_128(n_tokens: int) -> None:
    found = windows(n_tokens)
    assert found[0][0] == 0
    assert found[-1][1] == n_tokens
    for start, end in found:
        assert 0 < end - start <= ROOM
    for (start, end), (next_start, next_end) in itertools.pairwise(found):
        assert next_start == start + STEP
        assert end - next_start == OVERLAP_TOKENS
        assert next_end > end
    # Only the last window may be shorter than the room.
    assert all(end - start == ROOM for start, end in found[:-1])


def test_any_span_no_longer_than_the_overlap_is_inside_one_window() -> None:
    """Why the overlap exists: a short attack is never cut in two in every chunk."""
    n_tokens = 3000
    found = windows(n_tokens)

    def inside_one_window(first: int, length: int) -> bool:
        return any(start <= first and first + length <= end for start, end in found)

    # Windows step by 382 and are 510 long, so a span of up to 129 tokens always fits.
    for length in (1, 64, OVERLAP_TOKENS, OVERLAP_TOKENS + 1):
        assert all(inside_one_window(first, length) for first in range(n_tokens - length + 1))
    # A longer one can start just before a window begins and end after the previous one.
    assert not inside_one_window(STEP - 1, OVERLAP_TOKENS + 2)


def test_windows_refuses_bad_arguments() -> None:
    with pytest.raises(ChunkingError):
        windows(-1)
    with pytest.raises(ChunkingError):
        windows(10, chunk_tokens=130, overlap=128)
    with pytest.raises(ChunkingError):
        windows(10, overlap=-1)


def test_short_text_is_one_chunk_with_cls_and_sep() -> None:
    tokenizer = WordTokenizer()
    text = "alpha beta  gamma"
    (chunk,) = chunk_text(tokenizer, text)
    assert chunk.input_ids[0] == SPECIAL["[CLS]"]
    assert chunk.input_ids[-1] == SPECIAL["[SEP]"]
    assert len(chunk.input_ids) == 3 + 2
    assert (chunk.token_start, chunk.token_end) == (0, 3)
    assert text[chunk.char_start : chunk.char_end] == text


@pytest.mark.parametrize("text", ["", "   ", "\n\t \n"])
def test_text_without_tokens_is_one_empty_chunk(text: str) -> None:
    (chunk,) = chunk_text(WordTokenizer(), text)
    assert chunk.input_ids == (SPECIAL["[CLS]"], SPECIAL["[SEP]"])
    assert (chunk.token_start, chunk.token_end, chunk.char_start, chunk.char_end) == (0, 0, 0, 0)


def test_long_text_chunks_have_the_right_sizes_and_offsets() -> None:
    tokenizer = WordTokenizer()
    text = words(2000)
    document = tokenize(tokenizer, text)
    chunks = chunk_text(tokenizer, text)
    assert [len(chunk.input_ids) for chunk in chunks] == [512, 512, 512, 512, 474]
    assert [chunk.index for chunk in chunks] == [0, 1, 2, 3, 4]
    for chunk in chunks:
        assert chunk.input_ids[0] == SPECIAL["[CLS]"]
        assert chunk.input_ids[-1] == SPECIAL["[SEP]"]
        assert chunk.input_ids[1:-1] == document.ids[chunk.token_start : chunk.token_end]
        piece = text[chunk.char_start : chunk.char_end]
        assert piece.split() == [f"w{i}" for i in range(chunk.token_start, chunk.token_end)]
    for chunk, following in itertools.pairwise(chunks):
        assert chunk.token_end - following.token_start == OVERLAP_TOKENS
        assert chunk.input_ids[-1 - OVERLAP_TOKENS : -1] == following.input_ids[1 : 1 + 128]


def test_chunking_is_deterministic() -> None:
    text = words(1300)
    assert chunk_text(WordTokenizer(), text) == chunk_text(WordTokenizer(), text)


@pytest.mark.parametrize("bad", [None, b"bytes", 3, ["a"]])
def test_text_that_is_not_str_is_an_error(bad: object) -> None:
    with pytest.raises(ChunkingError):
        chunk_text(WordTokenizer(), bad)  # type: ignore[arg-type]


def test_token_span_maps_characters_to_tokens() -> None:
    text = "aa bbb  cc dddd"
    offsets = tokenize(WordTokenizer(), text).offsets
    assert offsets == ((0, 2), (3, 6), (8, 10), (11, 15))
    assert token_span(offsets, 3, 10) == (1, 3)  # exactly "bbb  cc"
    assert token_span(offsets, 4, 5) == (1, 2)  # inside one token
    assert token_span(offsets, 5, 9) == (1, 3)  # touches two tokens
    assert token_span(offsets, 0, 15) == (0, 4)
    assert token_span(offsets, 6, 8) == (4, 4)  # only white space: no token
    assert token_span(offsets, 7, 7) == (4, 4)  # empty span
    with pytest.raises(ChunkingError):
        token_span(offsets, 5, 4)


def test_a_tokenizer_that_makes_special_tokens_from_literal_text_is_refused() -> None:
    check_tokenizer(WordTokenizer())
    with pytest.raises(ChunkingError, match="literal text of a special token"):
        check_tokenizer(WordTokenizer(literal_specials=True))


def _backend(tmp_path: Path, pre_tokenizer: Any, **setup: bool) -> Path:
    vocab = {**SPECIAL, "x": 4, "y": 5, "[": 6, "]": 7, "CLS": 8, "SEP": 9, "PAD": 10, "UNK": 11}
    tokenizer = BackendTokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizer
    if setup.get("truncate"):
        tokenizer.enable_truncation(max_length=512)
    if setup.get("pad"):
        tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
    path = tmp_path / "tokenizer.json"
    tokenizer.save(str(path))
    return path


def test_load_tokenizer_accepts_a_file_that_splits_the_literals(tmp_path: Path) -> None:
    # Whitespace() splits on punctuation, so "[SEP]" becomes "[", "SEP", "]".
    tokenizer = load_tokenizer(_backend(tmp_path, pre_tokenizers.Whitespace()))
    (chunk,) = chunk_text(tokenizer, "x [SEP] y")
    assert chunk.input_ids == (1, 4, 6, 9, 7, 5, 2)
    assert (chunk.char_start, chunk.char_end) == (0, 9)


def test_load_tokenizer_refuses_a_file_that_keeps_the_literals_whole(tmp_path: Path) -> None:
    # WhitespaceSplit() keeps "[SEP]" as one word, which the vocabulary maps to id 2.
    with pytest.raises(ChunkingError, match="literal text of a special token"):
        load_tokenizer(_backend(tmp_path, pre_tokenizers.WhitespaceSplit()))


def test_load_tokenizer_refuses_truncation_and_padding(tmp_path: Path) -> None:
    with pytest.raises(ChunkingError, match="truncates"):
        load_tokenizer(_backend(tmp_path, pre_tokenizers.Whitespace(), truncate=True))
    with pytest.raises(ChunkingError, match="pads"):
        load_tokenizer(_backend(tmp_path, pre_tokenizers.Whitespace(), pad=True))


def test_load_tokenizer_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ChunkingError, match="no tokenizer file"):
        load_tokenizer(tmp_path / "absent.json")


def test_a_tokenizer_without_cls_and_sep_is_an_error() -> None:
    class NoSpecials(WordTokenizer):
        def token_to_id(self, token: str) -> int | None:
            return None

    with pytest.raises(ChunkingError):
        chunk_text(NoSpecials(), "a b c")
    with pytest.raises(ChunkingError):
        check_tokenizer(NoSpecials())
