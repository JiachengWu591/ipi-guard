"""Steps 1 and 2 of P1e: the scores on the half for repeated use (DECISIONS.md D-026).

    uv run python -m eval.external_scores guard-base    # GPU, fp32; also val and dev-real
    uv run python -m eval.external_scores d021          # the int8 file of D-021, on the CPU
    uv run python -m eval.external_scores tfidf         # retrained as D-003 §8 says
    uv run python -m eval.external_scores pilot         # step 2, after `training.pilot fit`

Every chunk goes through the model alone, without padding, and a document gets its highest
chunk score (D-003 §7). Rows hold ids and scores, no text: `eval/rows/p1e/external/`.

- guard-base is scored again on val and dev-real too, because the pilot's candidates are
  scored by the same code on the same GPU. The largest gap to the P2 rows (CPU, batched) goes
  into `run_meta.json`.
- The pilot is scored at four strengths. Strength 0 has to give exactly the scores of
  guard-base on val, and strength 1 those of the adapter before it is merged.
- D-021 and TF-IDF keep their committed rows of val and dev-real. Before TF-IDF scores
  anything else it has to give its committed val rows again.

Only `dev` is read. The half that is scored once has its own phase, and the five test sets are
never read here (CLAUDE.md).
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable, Sequence
from typing import Any

from eval.external_compare import (
    DEV_REAL,
    EXTERNAL_SPLIT,
    ROWS_DIR,
    STRENGTHS,
    strength_name,
)
from eval.external_sets import IDS, load_items
from ipiguard.chunking import chunk_text, load_tokenizer
from training.baselines import (
    GUARD_BASE_FIRST,
    GUARD_BASE_LAST,
    GUARD_BASE_MODEL,
    GUARD_BASE_NAME,
    GUARD_BASE_REVISION,
    TFIDF,
    TFIDF_NAME,
    Document,
    TfidfBaseline,
    baseline_train_rows,
    common_meta,
    documents_for,
    guard_base_tokenizer,
    read_rows,
    sha256_file,
    val_documents,
    version,
    write_meta,
    write_rows,
)
from training.baselines import ROWS_DIR as P2_ROWS
from training.build_tokenizer import TOKENIZER_JSON
from training.export_onnx import (
    SHIPPED,
    SHIPPED_ONNX,
    SHIPPED_SHA256,
    OnnxScorer,
    document_chunk_scores,
)

ChunkScorer = Callable[[Sequence[tuple[int, ...]]], list[float]]
MERGE_GAP = 1e-3  # probability; merging LoRA into fp32 weights rounds a little
# guard-base's tokenizer turns these into real special tokens wherever they stand in a text
# (plan, section 4.3). Every model here that uses that tokenizer is affected alike.
LITERALS = ("<bos>", "<eos>", "<mask>", "<pad>", "<unk>")


def external_documents() -> list[Document]:
    """All 4420 texts of the half for repeated use, checked against the committed ids."""
    return [Document(i.item_id, i.text) for i in load_items("dev")]


def external_meta() -> dict[str, Any]:
    return common_meta() | {"external_dev_ids_sha256": sha256_file(IDS / "dev.jsonl")}


def score_split(
    name: str, split: str, documents: Sequence[Document], tokenizer: Any, scorer: ChunkScorer
) -> dict[str, int]:
    """One chunk per call; writes the rows and returns the counts."""
    scores = [document_chunk_scores(tokenizer, scorer, d.text) for d in documents]
    write_rows(name, split, documents, scores, rows_dir=ROWS_DIR)
    return {"documents": len(documents), "chunks": sum(len(s) for s in scores)}


def largest_gap(a: dict[str, float], b: dict[str, float]) -> float:
    if a.keys() != b.keys():
        raise ValueError("the two score tables cover different documents")
    return max(abs(a[k] - b[k]) for k in a)


def run_guard_base() -> None:
    from training.pilot import guard_base_model, guard_base_scorer, scoring_meta
    from training.train import cuda_device

    device = cuda_device()
    tokenizer = guard_base_tokenizer()
    scorer = guard_base_scorer(guard_base_model().to(device).eval(), device)
    started = time.perf_counter()
    counts = {}
    texts = {EXTERNAL_SPLIT: external_documents(), "val": val_documents(),
             DEV_REAL: documents_for(DEV_REAL)}
    for split, documents in texts.items():
        counts[split] = score_split(GUARD_BASE_NAME, split, documents, tokenizer, scorer)
        print(f"guard-base {split}: {counts[split]}", flush=True)
    write_meta(GUARD_BASE_NAME, external_meta() | scoring_meta(device) | {
        "model_id": GUARD_BASE_MODEL, "revision": GUARD_BASE_REVISION,
        "chunk_specials": [GUARD_BASE_FIRST, GUARD_BASE_LAST],
        "counts": counts,
        "largest_gap_to_p2_rows": {
            split: largest_gap(read_rows(GUARD_BASE_NAME, split, ROWS_DIR),
                               read_rows(GUARD_BASE_NAME, split, P2_ROWS))
            for split in ("val", DEV_REAL)},
        "documents_with_special_token_literals": {
            split: sum(any(x in d.text for x in LITERALS) for d in documents)
            for split, documents in texts.items()},
        "seconds": round(time.perf_counter() - started, 1),
    }, rows_dir=ROWS_DIR)


def run_pilot() -> None:
    from training.pilot import Mixture, guard_base_scorer, scoring_meta, unmerged_model
    from training.train import cuda_device

    device = cuda_device()
    tokenizer = guard_base_tokenizer()
    val = val_documents()

    def val_scores(model: Any) -> dict[str, float]:
        scorer = guard_base_scorer(model, device)
        return {d.id: max(document_chunk_scores(tokenizer, scorer, d.text)) for d in val}

    as_trained = val_scores(unmerged_model(device))
    mixture = Mixture(device)
    checks = {
        "strength_0_against_guard_base_val": largest_gap(
            val_scores(mixture.at(0.0)), read_rows(GUARD_BASE_NAME, "val", ROWS_DIR)),
        "strength_1_against_the_unmerged_adapter_val": largest_gap(
            val_scores(mixture.at(1.0)), as_trained),
    }
    print(json.dumps(checks), flush=True)
    if checks["strength_0_against_guard_base_val"] != 0 or max(checks.values()) > MERGE_GAP:
        raise ValueError(f"the mixed models do not match their two ends: {checks}")
    texts = {EXTERNAL_SPLIT: external_documents(), "val": val,
             DEV_REAL: documents_for(DEV_REAL)}
    for strength in STRENGTHS:
        started = time.perf_counter()
        name, scorer = strength_name(strength), guard_base_scorer(mixture.at(strength), device)
        counts = {split: score_split(name, split, documents, tokenizer, scorer)
                  for split, documents in texts.items()}
        write_meta(name, external_meta() | scoring_meta(device) | {
            "strength": strength, "adapter_sha256": mixture.adapter_sha256,
            "base_model": {"id": GUARD_BASE_MODEL, "revision": GUARD_BASE_REVISION},
            "checks": checks, "counts": counts,
            "seconds": round(time.perf_counter() - started, 1),
        }, rows_dir=ROWS_DIR)
        print(f"{name}: {counts}", flush=True)


def run_d021() -> None:
    if sha256_file(SHIPPED_ONNX) != SHIPPED_SHA256:
        raise ValueError(f"{SHIPPED_ONNX} is not the file of D-021")
    started = time.perf_counter()
    counts = score_split(SHIPPED, EXTERNAL_SPLIT, external_documents(),
                         load_tokenizer(TOKENIZER_JSON), OnnxScorer(SHIPPED_ONNX))
    write_meta(SHIPPED, external_meta() | {
        "model": SHIPPED, "files": {"model.onnx": SHIPPED_SHA256},
        "score": "each chunk alone, no padding, softmax in float64",
        "device": "cpu (ONNX Runtime CPUExecutionProvider)",
        "counts": {EXTERNAL_SPLIT: counts},
        "val_and_dev_real": "the committed rows of P4, eval/rows/p4/onnx_int8_d021/",
        "seconds": round(time.perf_counter() - started, 1),
        "packages": {p: version(p) for p in ("onnxruntime", "tokenizers")},
    }, rows_dir=ROWS_DIR)
    print(f"{SHIPPED}: {counts}")


def run_tfidf() -> None:
    from training.metrics import document_score

    tokenizer = load_tokenizer(TOKENIZER_JSON)
    baseline = TfidfBaseline(TFIDF, tokenizer)
    baseline.fit(baseline_train_rows())
    val = val_documents()
    again = {d.id: document_score(s) for d, s in zip(val, baseline.chunk_scores(val),
                                                     strict=True)}
    gap = largest_gap(again, read_rows(TFIDF_NAME, "val", P2_ROWS))
    if gap > 1e-9:
        raise ValueError(f"the retrained TF-IDF is {gap} away from its committed val rows")
    documents = external_documents()
    write_rows(TFIDF_NAME, EXTERNAL_SPLIT, documents, baseline.chunk_scores(documents),
               rows_dir=ROWS_DIR)
    write_meta(TFIDF_NAME, external_meta() | {
        "baseline": "character n-gram TF-IDF + logistic regression (D-003 §8)",
        "train": baseline.train_counts,
        "largest_gap_to_p2_val_rows": gap,
        "val_and_dev_real": "the committed rows of P2, eval/rows/p2/tfidf/",
        "chunks": sum(len(chunk_text(tokenizer, d.text)) for d in documents),
        "packages": {p: version(p) for p in ("scikit-learn", "scipy", "numpy", "tokenizers")},
    }, rows_dir=ROWS_DIR)
    print(json.dumps({"tfidf": len(documents), "gap_to_p2_val": gap}))


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("model", choices=("guard-base", "d021", "tfidf", "pilot"))
    args = parser.parse_args()
    {"guard-base": run_guard_base, "d021": run_d021, "tfidf": run_tfidf,
     "pilot": run_pilot}[args.model]()


if __name__ == "__main__":
    main()
