"""Scan a text for instructions that are aimed at an AI and do not belong there.

    from ipiscan import Scanner

    scanner = Scanner()              # loads the model once; keep it
    result = scanner.scan(text)
    if result.flagged: ...           # result.score, result.label, result.chunks

The text is cut into overlapping chunks (`ipiscan.chunking`), each chunk is scored alone, and
the text gets its highest chunk score. All of it is scanned, however long it is. Anything that
goes wrong is raised as an `IpiscanError`; a result means every chunk was scored.
"""

from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ipiscan.chunking import ChunkingError, chunk_text
from ipiscan.errors import InputError, ModelError, ScanTimeout
from ipiscan.model import DEFAULT_VARIANT, Model, load

DEFAULT_THRESHOLD = 0.5  # fixed for the published numbers (PROJECT_SPEC §4.4)
INJECTION, NOTHING_FOUND = "injection", "nothing_found"


@dataclass(frozen=True)
class ChunkScore:
    """One chunk: its score, and the characters of the text it covers."""

    index: int
    score: float
    char_start: int
    char_end: int


@dataclass(frozen=True)
class ScanResult:
    """`score` is the highest chunk score; the text is flagged when it is above `threshold`.

    `label` is "injection" or "nothing_found". The second does not mean the text is safe: the
    model misses attacks (see the README).
    """

    score: float
    flagged: bool
    label: str
    threshold: float
    chunks: tuple[ChunkScore, ...]

    @property
    def worst(self) -> ChunkScore:
        return max(self.chunks, key=lambda chunk: chunk.score)

    def to_dict(self) -> dict[str, Any]:
        """For JSON. The text itself is never part of a result."""
        return asdict(self) | {"chunks": [asdict(chunk) for chunk in self.chunks]}


def injection_probability(clean: float, injection: float) -> float:
    """Softmax over the two logits, in float64."""
    if not (math.isfinite(clean) and math.isfinite(injection)):
        raise ModelError(f"the model returned ({clean}, {injection})")
    top = max(clean, injection)
    a, b = math.exp(clean - top), math.exp(injection - top)
    return b / (a + b)


def checked_threshold(threshold: float) -> float:
    if isinstance(threshold, bool) or not isinstance(threshold, int | float) \
            or not 0 <= threshold < 1:
        raise InputError(f"the threshold must be a number from 0 to below 1, not {threshold!r}")
    return float(threshold)


class Scanner:
    """A loaded model and a threshold. Loading takes a moment, so make one and keep it; it can
    be used from several threads."""

    def __init__(
        self,
        threshold: float = DEFAULT_THRESHOLD,
        *,
        variant: str = DEFAULT_VARIANT,
        model_dir: str | Path | None = None,
        timeout: float | None = None,
        threads: int = 0,
        model: Model | None = None,
    ) -> None:
        """`timeout`: seconds one scan may take; checked between chunks. `threads`: 0 leaves
        ONNX Runtime its own choice. `model`: one that is loaded already."""
        self.threshold = checked_threshold(threshold)
        if timeout is not None and not timeout > 0:
            raise InputError(f"the timeout must be above 0 seconds, not {timeout!r}")
        self.timeout = timeout
        self._model = model if model is not None else load(variant, model_dir, threads)

    def scan(self, text: str, *, threshold: float | None = None) -> ScanResult:
        limit = self.threshold if threshold is None else checked_threshold(threshold)
        if not isinstance(text, str):
            raise InputError(f"the text must be str, not {type(text).__name__}")
        try:
            text.encode("utf-8")
        except UnicodeEncodeError as error:
            raise InputError(f"the text is not valid Unicode: {error}") from error
        started = time.monotonic()
        try:
            chunks = chunk_text(self._model.tokenizer, text)
        except ChunkingError as error:
            raise InputError(str(error)) from error
        scores: list[ChunkScore] = []
        for chunk in chunks:
            if self.timeout is not None and time.monotonic() - started > self.timeout:
                raise ScanTimeout(
                    f"stopped after {self.timeout:g} s with {len(scores)} of {len(chunks)} "
                    "chunks scanned")
            probability = injection_probability(*self._model.logits(chunk.input_ids))
            scores.append(ChunkScore(chunk.index, probability, chunk.char_start, chunk.char_end))
        score = max(one.score for one in scores)
        flagged = score > limit
        return ScanResult(score, flagged, INJECTION if flagged else NOTHING_FOUND, limit,
                          tuple(scores))
