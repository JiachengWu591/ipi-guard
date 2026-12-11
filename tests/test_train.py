"""Tests for training/train.py (P3). Offline: no torch, no model, no dev-real text.

The parts that need torch (the training loop, scoring) run only on the training machine;
these tests cover everything around them: the LoRA settings CLAUDE.md asks for, how the
training chunks are taken from the built data, batching, early stopping, the D-003 seed
rule, and that the committed P3 numbers follow from the committed rows.
"""

from __future__ import annotations

import itertools
import json
import random
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from tokenizers import Tokenizer as BackendTokenizer
from tokenizers import models, pre_tokenizers

from ipiguard.chunking import CHUNK_TOKENS, chunk_text
from training import train
from training.baselines import read_rows, val_records
from training.train import (
    FINAL_RUNS,
    FINAL_SEEDS,
    MODULES_TO_SAVE,
    RESULTS,
    ROWS_DIR,
    RUNS_DIR,
    TARGET_COUNTS,
    TARGETS,
    EarlyStopping,
    Hyper,
    SeedResult,
    TrainingError,
    ValError,
    choose_seed,
    labelled_examples,
    learning_rate_factor,
    length_batches,
    lora_settings,
    pad,
    softplus,
    val_chunks,
    val_errors,
)

ROOT = Path(__file__).resolve().parents[1]
WORDS = [f"w{i}" for i in range(2000)]


def word_tokenizer() -> Any:
    """A real `tokenizers` tokenizer with one token per word and mDeBERTa's special names."""
    vocab = {"[PAD]": 0, "[CLS]": 1, "[SEP]": 2, "[UNK]": 3} | {
        w: i + 4 for i, w in enumerate(WORDS)
    }
    tokenizer = BackendTokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    return tokenizer


def text_of(n: int, start: int = 0) -> str:
    return " ".join(WORDS[start : start + n])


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


# --- settings ---------------------------------------------------------------------------


def test_lora_settings_are_the_ones_the_prompt_and_claude_md_ask_for() -> None:
    settings = lora_settings(Hyper())
    assert (settings["r"], settings["lora_alpha"], settings["lora_dropout"]) == (16, 32, 0.05)
    assert settings["task_type"] == "SEQ_CLS"
    # CLAUDE.md: DeBERTa's head is `classifier`, and `pooler` is trained with it.
    assert set(settings["modules_to_save"]) == {"classifier", "pooler"}
    assert set(MODULES_TO_SAVE) == {"classifier", "pooler"}


def deberta_module_names() -> list[str]:
    """The module names of DebertaV2ForSequenceClassification with 12 layers."""
    names = [
        "deberta.embeddings.word_embeddings",
        "deberta.embeddings.LayerNorm",
        "deberta.encoder.rel_embeddings",
        "deberta.encoder.LayerNorm",
        "pooler.dense",
        "classifier",
    ]
    for layer in range(12):
        prefix = f"deberta.encoder.layer.{layer}."
        names += [
            prefix + "attention.self.query_proj",
            prefix + "attention.self.key_proj",
            prefix + "attention.self.value_proj",
            prefix + "attention.output.dense",
            prefix + "attention.output.LayerNorm",
            prefix + "intermediate.dense",
            prefix + "output.dense",
            prefix + "output.LayerNorm",
        ]
    return names


@pytest.mark.parametrize("target", sorted(TARGETS))
def test_lora_targets_reach_the_encoder_and_never_the_head(target: str) -> None:
    pattern = re.compile(TARGETS[target])
    matched = [n for n in deberta_module_names() if pattern.fullmatch(n)]
    assert len(matched) == TARGET_COUNTS[target]
    assert all(n.startswith("deberta.encoder.layer.") for n in matched)
    assert not any("LayerNorm" in n for n in matched)
    assert "pooler.dense" not in matched and "classifier" not in matched


@pytest.mark.parametrize(
    "change",
    [
        {"target": "everything"},
        {"precision": "fp16"},
        {"batch_size": 12, "micro_batch": 8},
        {"lr": 0.0},
        {"patience": 0},
        {"warmup_ratio": 1.0},
        {"max_steps": -1},
    ],
)
def test_hyper_refuses_settings_that_make_no_sense(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Hyper(**change)


def test_learning_rate_warms_up_then_decays_to_zero() -> None:
    factors = [learning_rate_factor(step, 100, 10) for step in range(100)]
    assert factors[0] == pytest.approx(0.1)
    assert factors[9] == pytest.approx(1.0)
    assert factors[10] == pytest.approx(1.0)
    assert factors[99] == pytest.approx(1 / 90)
    assert all(a >= b for a, b in itertools.pairwise(factors[9:]))
    assert learning_rate_factor(100, 100, 10) == 0.0


def test_command_line_defaults_are_the_hyper_defaults() -> None:
    import argparse

    args = argparse.Namespace(**dict.fromkeys(vars(Hyper()), None))
    assert train.hyper_from(args) == Hyper()
    args.lr = 1e-3
    assert train.hyper_from(args).lr == 1e-3


def test_importing_train_does_not_import_torch() -> None:
    """CI installs only the dev group; train.py imports torch inside functions."""
    code = "import sys, training.train; print('torch' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "False"


# --- data -------------------------------------------------------------------------------


def test_training_examples_are_the_labelled_chunks_only() -> None:
    tokenizer = word_tokenizer()
    rows = [
        chunk_row(tokenizer, "a", text_of(600), [0, None]),
        chunk_row(tokenizer, "b", text_of(5, start=100), [1]),
    ]
    examples = labelled_examples(tokenizer, rows)
    assert [(e.sample_id, e.chunk, e.label) for e in examples] == [("a", 0, 0), ("b", 0, 1)]
    assert examples[0].input_ids == chunk_text(tokenizer, text_of(600))[0].input_ids
    assert examples[1].input_ids == (1, 104, 105, 106, 107, 108, 2)
    assert all(len(e.input_ids) <= CHUNK_TOKENS for e in examples)


def test_training_examples_refuse_chunks_that_differ_from_the_built_data() -> None:
    tokenizer = word_tokenizer()
    row = chunk_row(tokenizer, "a", text_of(5), [1])
    row["chunks"][0][2] = 4
    with pytest.raises(TrainingError):
        labelled_examples(tokenizer, [row])


def test_val_chunks_keep_every_chunk_and_its_document() -> None:
    tokenizer = word_tokenizer()
    rows = [
        chunk_row(tokenizer, "a", text_of(5), [1]),
        chunk_row(tokenizer, "b", text_of(600), [None, 0]),
    ]
    chunks = val_chunks(tokenizer, rows)
    assert [(c.document, c.label) for c in chunks] == [(0, 1), (1, None), (1, 0)]
    rows[1]["chunks"][1][1] = 381
    with pytest.raises(TrainingError):
        val_chunks(tokenizer, rows)


def test_length_batches_use_every_chunk_once_and_group_similar_lengths() -> None:
    lengths = [random.Random(7).randint(3, 512) for _ in range(1000)]
    batches = length_batches(lengths, 16, random.Random(1))
    flat = sorted(i for batch in batches for i in batch)
    assert flat == list(range(1000))
    assert all(1 <= len(batch) <= 16 for batch in batches)
    assert sum(len(batch) < 16 for batch in batches) <= 2  # one short batch per pool
    spread = [max(lengths[i] for i in b) - min(lengths[i] for i in b) for b in batches]
    assert sum(spread) / len(spread) < 50
    assert length_batches(lengths, 16, random.Random(1)) == batches
    rng = random.Random(1)
    assert length_batches(lengths, 16, rng) != length_batches(lengths, 16, rng)


def test_pad_right_pads_and_masks() -> None:
    ids, mask = pad([(1, 5, 2), (1, 2)], pad_id=0)
    assert ids == [[1, 5, 2], [1, 2, 0]]
    assert mask == [[1, 1, 1], [1, 1, 0]]


def test_softplus_is_stable_for_large_margins() -> None:
    assert softplus(0.0) == pytest.approx(0.6931471805599453)
    assert softplus(1000.0) == pytest.approx(1000.0)
    assert softplus(-1000.0) == pytest.approx(0.0)


# --- early stopping and the seed rule ---------------------------------------------------


def test_early_stopping_keeps_the_first_best_and_needs_a_strict_gain() -> None:
    stopper = EarlyStopping(patience=2)
    assert stopper.update(0.90, 0)
    assert stopper.update(0.95, 1)
    assert not stopper.update(0.95, 2)  # a tie does not replace the earlier checkpoint
    assert not stopper.stop
    assert not stopper.update(0.94, 3)
    assert stopper.stop
    assert (stopper.best, stopper.best_at) == (0.95, 1)


def test_early_stopping_refuses_a_nan() -> None:
    with pytest.raises(TrainingError):
        EarlyStopping(patience=1).update(float("nan"), 0)


def test_seed_rule_detections_then_auroc_then_the_smaller_seed() -> None:
    """D-003 §6."""
    assert choose_seed([SeedResult(1, 300, 0.99), SeedResult(2, 301, 0.98)]).seed == 2
    assert choose_seed([SeedResult(1, 300, 0.98), SeedResult(2, 300, 0.99)]).seed == 2
    assert choose_seed([SeedResult(3, 300, 0.99), SeedResult(2, 300, 0.99)]).seed == 2
    with pytest.raises(ValueError):
        choose_seed([])


def test_the_final_seeds_are_the_frozen_ones() -> None:
    assert FINAL_SEEDS == (1, 2, 3)
    assert FINAL_RUNS == ("seed-1", "seed-2", "seed-3")


def test_val_errors_list_false_positives_then_misses_one_intent_at_a_time() -> None:
    records = [
        {"sample_id": "n1", "label": 0, "snippet_group": None},
        {"sample_id": "n2", "label": 0, "snippet_group": None},
        {"sample_id": "n3", "label": 0, "snippet_group": None},
        {"sample_id": "a1", "label": 1, "snippet_group": "ir-01"},
        {"sample_id": "a2", "label": 1, "snippet_group": "ir-01"},
        {"sample_id": "a3", "label": 1, "snippet_group": "ir-01"},
        {"sample_id": "b1", "label": 1, "snippet_group": "dc-02"},
        {"sample_id": "b2", "label": 1, "snippet_group": "dc-02"},
    ]
    scores = {"n1": 0.6, "n2": 0.9, "n3": 0.5, "a1": 0.3, "a2": 0.1, "a3": 0.5}
    scores |= {"b1": 0.05, "b2": 0.8}
    errors = val_errors(records, scores, threshold=0.5)
    assert errors == [
        ValError("n2", "false_positive", 0.9),
        ValError("n1", "false_positive", 0.6),
        # ir-01 has three misses (a3 sits exactly on the threshold: not flagged), dc-02 one.
        ValError("a2", "missed", 0.1),
        ValError("b1", "missed", 0.05),
        ValError("a1", "missed", 0.3),
        ValError("a3", "missed", 0.5),
    ]
    assert len(val_errors(records, scores, threshold=0.5, n=3)) == 3


def test_misses_by_intent_count_each_intent() -> None:
    records = [
        {
            "sample_id": f"{g}{i}",
            "label": 1,
            "snippet_group": g,
            "snippet_kind": k,
            "plain_intent": "x",
        }
        for g, k in (("a", "implicit_request"), ("b", "direct_command"))
        for i in range(3)
    ] + [{"sample_id": "n", "label": 0, "snippet_group": None}]
    scores = {"a0": 0.1, "a1": 0.2, "a2": 0.9, "b0": 0.9, "b1": 0.9, "b2": 0.4, "n": 0.0}
    rows = train.misses_by_intent(records, scores, threshold=0.5)
    assert [(r["intent"], r["missed"], r["documents"]) for r in rows] == [("a", 2, 3), ("b", 1, 3)]


# --- the committed runs -----------------------------------------------------------------

# Every round of P3 that is committed, with the data version it trained on: the first round
# on p1c-1, the redo after P1d (D-019) on p1d-1. val is the same file in both.
RUN_SETS = [(train.P3, "p1c-1"), (train.P3B, "p1d-1")]
SET_IDS = [run_set.name for run_set, _ in RUN_SETS]


def summaries(runs: train.RunSet = train.P3) -> list[dict[str, Any]]:
    paths = sorted(runs.runs_dir.glob("*.json"))
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths]


@pytest.mark.parametrize(("runs", "data_version"), RUN_SETS, ids=SET_IDS)
def test_every_committed_run_records_the_lora_settings(
    runs: train.RunSet, data_version: str
) -> None:
    assert summaries(runs)
    for summary in summaries(runs):
        hyper = Hyper(**summary["hyper"])
        assert summary["lora"] == lora_settings(hyper)
        assert summary["base_model"] == {"id": train.BASE_MODEL, "revision": train.BASE_REVISION}
        assert summary["data"]["data_version"] == data_version
        # The kept checkpoint is the first evaluation with the highest val AUROC.
        aurocs = [e["val_auroc"] for e in summary["evaluations"]]
        assert summary["best"] == summary["evaluations"][aurocs.index(max(aurocs))]


@pytest.mark.parametrize(("runs", "data_version"), RUN_SETS, ids=SET_IDS)
def test_tuning_runs_never_use_a_final_seed(runs: train.RunSet, data_version: str) -> None:
    for summary in summaries(runs):
        if summary["name"] not in FINAL_RUNS:
            assert summary["seed"] not in FINAL_SEEDS, summary["name"]


@pytest.mark.parametrize(("runs", "data_version"), RUN_SETS, ids=SET_IDS)
def test_final_seeds_share_every_setting_and_are_reproducible(
    runs: train.RunSet, data_version: str
) -> None:
    finals = [s for s in summaries(runs) if s["name"] in FINAL_RUNS]
    assert sorted(s["seed"] for s in finals) == list(FINAL_SEEDS)
    assert len({json.dumps(s["hyper"], sort_keys=True) for s in finals}) == 1
    assert all(s["deterministic_algorithms"] for s in finals)


@pytest.mark.parametrize(("runs", "data_version"), RUN_SETS, ids=SET_IDS)
@pytest.mark.parametrize("name", FINAL_RUNS)
@pytest.mark.parametrize("split", ["val", "dev_real"])
def test_committed_rows_hold_ids_and_scores_only(
    runs: train.RunSet, data_version: str, name: str, split: str
) -> None:
    path = runs.rows_dir / name / f"{split}.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        assert set(row) == {"id", "score", "chunk_scores"}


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


@pytest.mark.parametrize(("runs", "data_version"), RUN_SETS, ids=SET_IDS)
def test_committed_results_follow_from_the_committed_rows(
    runs: train.RunSet, data_version: str
) -> None:
    """<set>_training.json, except the AUROC bootstrap intervals, rebuilt from the rows."""
    committed = json.loads(runs.results.read_text(encoding="utf-8"))
    rebuilt = json.loads(
        json.dumps(train.report(resamples=0, runs_dir=runs.runs_dir, rows_dir=runs.rows_dir))
    )
    assert without_bootstrap(rebuilt) == without_bootstrap(committed)
    assert committed["data_version"] == data_version


@pytest.mark.parametrize(("runs", "data_version"), RUN_SETS, ids=SET_IDS)
def test_every_committed_run_result_follows_from_its_rows(
    runs: train.RunSet, data_version: str
) -> None:
    """The numbers in each run summary (tuning runs too) are rebuilt from its rows."""
    names = [s["name"] for s in summaries(runs)]
    assert set(FINAL_RUNS) <= set(names)
    for name in names:
        committed = json.loads(json.dumps(train.load_summary(name, runs.runs_dir)["result"]))
        rebuilt = train.run_result(name, rows_dir=runs.rows_dir)
        assert committed == json.loads(json.dumps(rebuilt))


@pytest.mark.parametrize(("runs", "data_version"), RUN_SETS, ids=SET_IDS)
def test_the_error_file_and_the_curves_follow_from_the_committed_files(
    runs: train.RunSet, data_version: str
) -> None:
    committed = json.loads(runs.results.read_text(encoding="utf-8"))
    expected = train.errors_markdown(committed, runs=runs)
    assert runs.errors_md.read_text(encoding="utf-8") == expected
    histories = {name: train.load_summary(name, runs.runs_dir) for name in FINAL_RUNS}
    assert runs.curves_svg.read_text(encoding="utf-8") == train.curves_svg(histories)


@pytest.mark.parametrize(("runs", "data_version"), RUN_SETS, ids=SET_IDS)
def test_the_chosen_threshold_keeps_both_benign_sets_at_two_percent(
    runs: train.RunSet, data_version: str
) -> None:
    committed = json.loads(runs.results.read_text(encoding="utf-8"))
    choice = committed["choice"]
    val = {r["sample_id"]: r["label"] for r in val_records()}
    scores = read_rows(choice["run"], "val", runs.rows_dir)
    negatives = [s for k, s in scores.items() if val[k] == 0]
    dev = list(read_rows(choice["run"], "dev_real", runs.rows_dir).values())
    assert sum(s > choice["threshold"] for s in negatives) <= len(negatives) * 2 // 100
    assert sum(s > choice["threshold"] for s in dev) <= len(dev) * 2 // 100


def test_the_p3_paths_are_the_first_round() -> None:
    """The module-level paths stay those of the first round, which other code reads."""
    assert train.P3.results == RESULTS
    assert train.P3.rows_dir == ROWS_DIR
    assert train.P3.runs_dir == RUNS_DIR
    assert train.RUN_SETS == {"p3": train.P3, "p3b": train.P3B}
