"""Cut a document into the chunks the model scores (PROJECT_SPEC §3.2).

Every chunk is at most 512 tokens including `[CLS]` and `[SEP]`, and neighbouring chunks
share 128 tokens of the document. Training, evaluation and inference all call
`chunk_text`; there is no second implementation (CLAUDE.md).

    tokenizer = load_tokenizer(path_to_tokenizer_json)
    for chunk in chunk_text(tokenizer, text):
        chunk.input_ids          # [CLS] + up to 510 tokens of the document + [SEP]

How a document is cut
- The whole text is tokenized once, without special tokens and without truncation.
- A window of 510 tokens moves over the token sequence in steps of 382, so two
  neighbouring windows share 128 tokens. The last window ends at the last token and may
  be shorter. A text of at most 510 tokens is one chunk.
- A text with no tokens at all (empty, or only white space) is one chunk that holds
  `[CLS] [SEP]` and nothing else, so every text has at least one chunk to score.

Each chunk also records which tokens and which characters of the document it covers.
The data builder uses that to decide whether a chunk contains an inserted attack
completely, partly or not at all.

The tokenizer has to be the `tokenizer.json` written by `training/build_tokenizer.py`
(DECISIONS.md D-010): `load_tokenizer` refuses a file that truncates, pads, or turns
the literal text `[CLS]` into a special token (D-011).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

CHUNK_TOKENS = 512  # per chunk, special tokens included
OVERLAP_TOKENS = 128  # document tokens shared by two neighbouring chunks

CLS_TOKEN = "[CLS]"
SEP_TOKEN = "[SEP]"
PAD_TOKEN = "[PAD]"
UNK_TOKEN = "[UNK]"

# Text a correct tokenizer breaks into ordinary pieces (DECISIONS.md D-011).
_LITERAL_PROBE = "[CLS] [SEP] [PAD] [UNK] x[SEP]y"


class ChunkingError(ValueError):
    """The input or the tokenizer cannot be chunked. Never a reason to call text safe."""


class Encoding(Protocol):
    """What chunking reads from a tokenized text: ids and character offsets."""

    @property
    def ids(self) -> Sequence[int]: ...

    @property
    def offsets(self) -> Sequence[tuple[int, int]]: ...


class Tokenizer(Protocol):
    """The part of `tokenizers.Tokenizer` that chunking uses."""

    def encode(self, sequence: str, *, add_special_tokens: bool = ...) -> Encoding: ...

    def token_to_id(self, token: str) -> int | None: ...


@dataclass(frozen=True)
class Chunk:
    """One model input and the part of the document it covers.

    `token_start:token_end` indexes the document's token sequence (without special
    tokens). `char_start:char_end` is the same stretch in characters of the original
    text; both are 0 for the empty chunk of a text without tokens.
    """

    index: int
    input_ids: tuple[int, ...]
    token_start: int
    token_end: int
    char_start: int
    char_end: int


@dataclass(frozen=True)
class Tokenized:
    """A whole document as tokens, before it is cut into chunks."""

    ids: tuple[int, ...]
    offsets: tuple[tuple[int, int], ...]


def windows(
    n_tokens: int, chunk_tokens: int = CHUNK_TOKENS, overlap: int = OVERLAP_TOKENS
) -> list[tuple[int, int]]:
    """Token windows `[start, end)` over a document of `n_tokens` tokens.

    Each window leaves room for `[CLS]` and `[SEP]`. Always at least one window; for a
    document without tokens it is the empty window `(0, 0)`.
    """
    room = chunk_tokens - 2
    if n_tokens < 0:
        raise ChunkingError("a document cannot have a negative number of tokens")
    if not 0 <= overlap < room:
        raise ChunkingError("the overlap must be smaller than the room for document tokens")
    found = []
    start = 0
    while True:
        end = min(start + room, n_tokens)
        found.append((start, end))
        if end == n_tokens:
            return found
        start += room - overlap


def tokenize(tokenizer: Tokenizer, text: str) -> Tokenized:
    """The whole text as document tokens: no special tokens, no truncation."""
    if not isinstance(text, str):
        raise ChunkingError(f"text must be str, got {type(text).__name__}")
    encoding = tokenizer.encode(text, add_special_tokens=False)
    ids = tuple(int(i) for i in encoding.ids)
    offsets = tuple((int(start), int(end)) for start, end in encoding.offsets)
    if len(ids) != len(offsets):
        raise ChunkingError("the tokenizer returned ids and offsets of different lengths")
    return Tokenized(ids, offsets)


def special_ids(tokenizer: Tokenizer) -> tuple[int, int]:
    """The ids of `[CLS]` and `[SEP]`."""
    cls_id, sep_id = tokenizer.token_to_id(CLS_TOKEN), tokenizer.token_to_id(SEP_TOKEN)
    if cls_id is None or sep_id is None:
        raise ChunkingError(f"the tokenizer has no {CLS_TOKEN} or no {SEP_TOKEN} token")
    return cls_id, sep_id


def chunk_tokenized(tokenizer: Tokenizer, document: Tokenized) -> list[Chunk]:
    cls_id, sep_id = special_ids(tokenizer)
    chunks = []
    for index, (start, end) in enumerate(windows(len(document.ids))):
        if start == end:
            char_start = char_end = 0
        else:
            covered = document.offsets[start:end]
            char_start = min(offset[0] for offset in covered)
            char_end = max(offset[1] for offset in covered)
        chunks.append(
            Chunk(
                index=index,
                input_ids=(cls_id, *document.ids[start:end], sep_id),
                token_start=start,
                token_end=end,
                char_start=char_start,
                char_end=char_end,
            )
        )
    return chunks


def chunk_text(tokenizer: Tokenizer, text: str) -> list[Chunk]:
    """The chunks of `text`, in document order. Never empty."""
    return chunk_tokenized(tokenizer, tokenize(tokenizer, text))


def token_span(
    offsets: Sequence[tuple[int, int]], char_start: int, char_end: int
) -> tuple[int, int]:
    """The tokens `[first, last + 1)` that touch the characters `[char_start, char_end)`.

    A token touches the span if it shares at least one character with it. Returns an
    empty range `(n, n)` if no token does, which happens when the span holds only
    characters the tokenizer drops.
    """
    if not 0 <= char_start <= char_end:
        raise ChunkingError(f"not a character span: [{char_start}, {char_end})")
    touching = [
        index
        for index, (start, end) in enumerate(offsets)
        if start < char_end and end > char_start
    ]
    if not touching:
        return (len(offsets), len(offsets))
    return (touching[0], touching[-1] + 1)


def check_tokenizer(tokenizer: Any) -> None:
    """Refuse a tokenizer that would silently change what the model is shown."""
    if getattr(tokenizer, "truncation", None) is not None:
        raise ChunkingError("the tokenizer truncates; chunking needs the whole document")
    if getattr(tokenizer, "padding", None) is not None:
        raise ChunkingError("the tokenizer pads; chunking builds each input itself")
    reserved = {tokenizer.token_to_id(token) for token in (PAD_TOKEN, CLS_TOKEN, SEP_TOKEN)}
    if None in reserved:
        raise ChunkingError("the tokenizer lacks [PAD], [CLS] or [SEP]")
    unk_id = tokenizer.token_to_id(UNK_TOKEN)
    if unk_id is not None:
        reserved.add(unk_id)
    leaked = reserved & set(tokenizer.encode(_LITERAL_PROBE, add_special_tokens=False).ids)
    if leaked:
        raise ChunkingError(
            "the tokenizer turns the literal text of a special token into that token "
            f"(ids {sorted(leaked)}); use the tokenizer.json from training/build_tokenizer.py"
        )


def load_tokenizer(path: str | Path) -> Tokenizer:
    """Load a `tokenizer.json` with the `tokenizers` library and check it is usable."""
    from tokenizers import Tokenizer as BackendTokenizer

    path = Path(path)
    if not path.is_file():
        raise ChunkingError(f"no tokenizer file at {path}")
    tokenizer: Tokenizer = BackendTokenizer.from_file(str(path))
    check_tokenizer(tokenizer)
    return tokenizer
