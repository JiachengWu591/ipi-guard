"""eval/guard_base_latency.py: the inputs it times, and the committed numbers. Offline."""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

from eval import guard_base_latency as latency
from training.baselines import Document


@dataclass
class FakeEncoding:
    ids: list[int]
    offsets: list[tuple[int, int]]


class FakeTokenizer:
    """One token per character."""

    def encode(self, sequence: str, *, add_special_tokens: bool = True) -> FakeEncoding:
        return FakeEncoding([ord(c) for c in sequence],
                            [(i, i + 1) for i in range(len(sequence))])

    def token_to_id(self, token: str) -> int | None:
        return {"[CLS]": 1, "[SEP]": 2}.get(token)


def documents(lengths: list[int]) -> list[Document]:
    return [Document(f"doc-{i}", "x" * n) for i, n in enumerate(lengths)]


def test_timed_chunks_are_full(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(latency, "TEXTS_PER_LANGUAGE", 2)
    chunks = latency.full_chunks(FakeTokenizer(), documents([100, 900, 509, 510, 600]))
    assert [len(c) for c in chunks] == [512, 512]
    with pytest.raises(ValueError, match="only 1"):
        latency.full_chunks(FakeTokenizer(), documents([100, 900]))


def test_the_long_document_is_cut_like_any_other() -> None:
    pieces = latency.long_document(FakeTokenizer(), documents([700, 700, 700, 700]))
    # 2000 tokens, 510 per window, 128 shared: the five chunks of P0 and P4.
    assert [len(p) for p in pieces] == [512, 512, 512, 512, 474]
    assert all(p[0] == 1 and p[-1] == 2 for p in pieces)
    with pytest.raises(ValueError, match="too short"):
        latency.long_document(FakeTokenizer(), documents([700]))


def test_cpu_load() -> None:
    assert latency.busy_percent((0, 0), (90, 100)) == 10.0
    assert latency.busy_percent((50, 100), (50, 200)) == 100.0
    with pytest.raises(ValueError, match="CPU load"):
        latency.busy_percent((0, 100), (0, 100))


def test_one_busy_sample_is_enough_to_time_again() -> None:
    assert not latency.is_idle(None)
    assert latency.is_idle({"cpu_busy_percent": {"before": 3.0, "after": 10.0}})
    assert not latency.is_idle({"cpu_busy_percent": {"before": 3.0, "after": 10.1}})


@pytest.mark.skipif(not latency.RESULTS.exists(), reason="the measurement is not committed")
def test_the_committed_summary_can_be_rebuilt() -> None:
    saved = json.loads(latency.RESULTS.read_text(encoding="utf-8"))
    assert saved == json.loads(json.dumps(latency.report()))
    timing = json.loads(latency.TIMING.read_text(encoding="utf-8"))
    assert set(timing["timings"]) == set(latency.TIMED)
    assert all(
        saved["variants"][name]["cpu_was_idle"] == latency.is_idle(timed)
        for name, timed in timing["timings"].items()
    )


@pytest.mark.skipif(not latency.ROWS_DIR.exists(), reason="the rows are not committed")
def test_rows_hold_ids_and_scores_only() -> None:
    for name in latency.VARIANTS:
        for line in (latency.ROWS_DIR / name / "val.jsonl").read_text("utf-8").splitlines():
            assert set(json.loads(line)) == {"id", "score", "chunk_scores"}
