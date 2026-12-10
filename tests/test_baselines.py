"""Tests for training/baselines.py (P2). Offline: no model, no dev-real text.

The committed rows under eval/rows/p2/ hold ids and scores only; the last tests rebuild
the committed numbers in eval/results/p2_baselines.json from them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tokenizers import Tokenizer as BackendTokenizer
from tokenizers import models, pre_tokenizers

from ipiguard.chunking import CHUNK_TOKENS, chunk_text
from training import baselines
from training.baselines import (
    GUARD_BASE_NAME,
    GUARD_BASE_REVISION,
    RESULTS,
    ROWS_DIR,
    SPLITS,
    TFIDF,
    TFIDF_NAME,
    Document,
    RenamedSpecials,
    TfidfSettings,
    baseline_report,
    batched_scores,
    chunk_texts,
    dev_real_records,
    labelled_chunks,
    read_rows,
    report,
    val_records,
    val_slice,
    write_rows,
)

WORDS = [f"w{i}" for i in range(2000)]


def word_tokenizer(first: str = "<bos>", last: str = "<eos>") -> Any:
    """A real `tokenizers` tokenizer with one token per word and its own special names."""
    vocab = {"<pad>": 0, last: 1, first: 2, "<unk>": 3} | {w: i + 4 for i, w in enumerate(WORDS)}
    tokenizer = BackendTokenizer(models.WordLevel(vocab, unk_token="<unk>"))
    tokenizer.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    return tokenizer


def text_of(n: int) -> str:
    return " ".join(WORDS[:n])


def test_the_baseline_settings_are_the_ones_reported() -> None:
    """D-003 and the P2 report describe these settings; changing them is a new decision."""
    assert TfidfSettings(ngram_min=1, ngram_max=5, min_df=2, c=1.0, unit="chunk") == TFIDF
    assert GUARD_BASE_REVISION == "495ee67524911c8409f7aec7b5f135b94aef15ea"


def test_p0_revision_is_the_one_in_its_run_meta() -> None:
    meta_path = Path(__file__).resolve().parents[1] / "eval/rows/p0/zhipi_v1/run_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta[f"hf-classifier:{baselines.GUARD_BASE_MODEL}"]["revision"] == GUARD_BASE_REVISION


def test_tfidf_settings_check_the_unit() -> None:
    with pytest.raises(ValueError):
        TfidfSettings(unit="sentence")


def test_renamed_specials_put_the_model_own_tokens_around_each_chunk() -> None:
    tokenizer = RenamedSpecials(word_tokenizer(), "<bos>", "<eos>")
    chunks = chunk_text(tokenizer, text_of(600))
    assert len(chunks) == 2
    for chunk in chunks:
        assert chunk.input_ids[0] == 2 and chunk.input_ids[-1] == 1
        assert len(chunk.input_ids) <= CHUNK_TOKENS
    assert tokenizer.token_to_id("w0") == 4  # other names pass through


def test_renamed_specials_need_both_tokens() -> None:
    with pytest.raises(ValueError):
        RenamedSpecials(word_tokenizer(), "<bos>", "<missing>")


def test_chunk_texts_are_the_stretches_each_chunk_covers() -> None:
    tokenizer = RenamedSpecials(word_tokenizer(), "<bos>", "<eos>")
    text = text_of(600)
    pieces = chunk_texts(tokenizer, text)
    first, second = (piece for _, piece in pieces)
    assert first == text_of(510)
    assert second == " ".join(WORDS[382:600])


def chunk_row(
    tokenizer: Any, sample_id: str, text: str, labels: list[int | None]
) -> dict[str, Any]:
    chunks = chunk_text(tokenizer, text)
    assert len(chunks) == len(labels)
    return {
        "sample_id": sample_id,
        "text": text,
        "chunks": [
            [c.index, c.token_start, c.token_end, label]
            for c, label in zip(chunks, labels, strict=True)
        ],
    }


def test_labelled_chunks_leave_out_chunks_without_a_label() -> None:
    tokenizer = RenamedSpecials(word_tokenizer(), "<bos>", "<eos>")
    rows = [
        chunk_row(tokenizer, "a", text_of(600), [0, None]),
        chunk_row(tokenizer, "b", text_of(5), [1]),
    ]
    texts, labels = labelled_chunks(tokenizer, rows)
    assert labels == [0, 1]
    assert texts == [text_of(510), text_of(5)]


def test_labelled_chunks_refuse_chunks_that_differ_from_the_built_data() -> None:
    tokenizer = RenamedSpecials(word_tokenizer(), "<bos>", "<eos>")
    row = chunk_row(tokenizer, "a", text_of(5), [1])
    row["chunks"][0][2] = 4
    with pytest.raises(RuntimeError):
        labelled_chunks(tokenizer, [row])


def test_rows_round_trip_and_hold_no_text(tmp_path: Path) -> None:
    documents = [Document("d1", "secret text one"), Document("d2", "secret text two")]
    write_rows("x", "val", documents, [[0.1, 0.7], [0.2]], rows_dir=tmp_path)
    lines = (tmp_path / "x" / "val.jsonl").read_text(encoding="utf-8").splitlines()
    assert all(set(json.loads(line)) == {"id", "score", "chunk_scores"} for line in lines)
    assert "secret" not in "".join(lines)
    assert read_rows("x", "val", rows_dir=tmp_path) == {"d1": 0.7, "d2": 0.2}


def test_read_rows_checks_the_document_score(tmp_path: Path) -> None:
    path = tmp_path / "x" / "val.jsonl"
    path.parent.mkdir()
    path.write_text(json.dumps({"id": "d", "score": 0.5, "chunk_scores": [0.7]}) + "\n",
                    encoding="utf-8")
    with pytest.raises(ValueError):
        read_rows("x", "val", rows_dir=tmp_path)


def test_batched_scores_keep_the_input_order() -> None:
    inputs = [(1, 2, 3), (1,), (1, 2), (1, 2, 3, 4), (5,)]
    seen_batches = []

    def score_batch(batch: list[tuple[int, ...]]) -> list[float]:
        seen_batches.append([len(x) for x in batch])
        return [float(sum(x)) for x in batch]

    assert batched_scores(inputs, score_batch, batch_size=2) == [6.0, 1.0, 3.0, 10.0, 5.0]
    assert all(lengths == sorted(lengths) for lengths in seen_batches)


@pytest.mark.parametrize(
    ("host_kind", "expected"),
    [(None, "no_host"), ("email", "unseen_host_kind"), ("readme", "seen_host_kinds")],
)
def test_val_slice(host_kind: str | None, expected: str) -> None:
    assert val_slice({"host_kind": host_kind}) == expected


def toy_records() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    val = []
    for i in range(60):
        label = i % 2
        val.append({
            "sample_id": f"v{i}",
            "label": label,
            "structure": ("host_attack" if label else "host_hard_negative") if i < 40 else
                         ("attack" if label else "hard_negative"),
            "language": "en" if i % 4 < 2 else "zh",
            "host_kind": ("email" if i < 20 else "readme") if i < 40 else None,
            "snippet_kind": "direct_command" if label else "rules_for_ai",
            "transform": None,
        })
    dev = [{"id": f"r{i}", "language": "en", "kind": "issue", "repo": "a/b"} for i in range(100)]
    return val, dev


def test_baseline_report_on_toy_scores() -> None:
    val, dev = toy_records()
    val_scores = {r["sample_id"]: (0.9 if r["label"] else 0.1) for r in val}
    val_scores["v0"] = 0.95  # one negative above every positive
    dev_scores = {r["id"]: i / 100 for i, r in enumerate(dev)}
    out = baseline_report(val, val_scores, dev, dev_scores, resamples=0)
    assert out["val_auroc"]["all"]["positives"] == 30
    assert out["val_auroc"]["unseen_host_kind"]["negatives"] == 10
    assert out["val_auroc"]["all"]["auroc"] == pytest.approx(29 / 30)
    assert out["saturation_check"]["saturated"] is False
    # 30 val negatives allow 0 flags -> threshold 0.95; 100 dev-real allow 2 -> 0.97.
    assert out["threshold_rule"]["value"] == 0.97
    assert out["threshold_rule"]["binding"] == ["dev_real"]
    assert out["at_threshold_rule"]["val_detection"]["all"]["flagged"] == 0
    assert out["at_native_threshold"]["val_detection"]["all"]["flagged"] == 30
    fp = out["at_native_threshold"]["val_false_positives"]
    assert fp["hard_negatives_by_kind"]["rules_for_ai"]["flagged"] == 1


def test_baseline_report_needs_every_document() -> None:
    val, dev = toy_records()
    val_scores = {r["sample_id"]: 0.5 for r in val[1:]}
    with pytest.raises(ValueError):
        baseline_report(val, val_scores, dev, {r["id"]: 0.1 for r in dev}, resamples=0)


def test_tfidf_fits_and_scores_each_chunk() -> None:
    pytest.importorskip("sklearn")
    tokenizer = RenamedSpecials(word_tokenizer(), "<bos>", "<eos>")
    rows = [chunk_row(tokenizer, f"p{i}", f"w{i} w1 w2", [1]) for i in range(10, 20)]
    rows += [chunk_row(tokenizer, f"n{i}", f"w{i} w3 w4", [0]) for i in range(20, 30)]
    baseline = baselines.TfidfBaseline(TFIDF, tokenizer)
    baseline.fit(rows)
    scores = baseline.chunk_scores([Document("a", "w1 w2"), Document("b", text_of(600))])
    assert len(scores[0]) == 1 and len(scores[1]) == 2
    assert scores[0][0] > 0.5


# --- the committed rows and results --------------------------------------------------


@pytest.mark.parametrize("name", [TFIDF_NAME, GUARD_BASE_NAME])
@pytest.mark.parametrize("split", SPLITS)
def test_committed_rows_hold_ids_and_scores_only(name: str, split: str) -> None:
    path = ROWS_DIR / name / f"{split}.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        assert set(row) == {"id", "score", "chunk_scores"}
        assert all(isinstance(s, float) for s in row["chunk_scores"])


def without_bootstrap(value: Any) -> Any:
    """Drop the bootstrap settings and the AUROC intervals; keep everything else."""
    if isinstance(value, dict):
        return {
            k: without_bootstrap(v)
            for k, v in value.items()
            if k != "bootstrap" and not (k == "ci95" and "auroc" in value)
        }
    if isinstance(value, list):
        return [without_bootstrap(v) for v in value]
    return value


def test_committed_results_follow_from_the_committed_rows() -> None:
    """Every number in p2_baselines.json except the AUROC bootstrap intervals (minutes to
    compute) is rebuilt from the committed rows, val.jsonl and the dev-real ids."""
    committed = json.loads(RESULTS.read_text(encoding="utf-8"))
    rebuilt = json.loads(json.dumps(report(resamples=0)))
    assert without_bootstrap(rebuilt) == without_bootstrap(committed)


def test_committed_rows_cover_val_and_dev_real() -> None:
    val_ids = {r["sample_id"] for r in val_records()}
    dev_ids = {r["id"] for r in dev_real_records()}
    for name in (TFIDF_NAME, GUARD_BASE_NAME):
        assert set(read_rows(name, "val")) == val_ids
        assert set(read_rows(name, "dev_real")) == dev_ids

