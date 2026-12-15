"""Why run 2 met a stop condition: the conversion, the code, or the model? (DECISIONS.md D-036)

    uv run python -m eval.gate_run_2_check     # writes eval/results/gate_run_2_check.json

Run after the second quality-gate run flagged 9 of the 165 synthetic harmless issues, one more
than the gate allows. No model sees a text here. The scores are the committed rows; the texts of
the test sets are only tokenized again, and only counts come out: no text, no id, no single score
of a document. Nothing was changed because of what it shows.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from eval import verify
from eval.run_gates import GATES_DIR, SETS, load_set, texts_digest
from eval.version_compare import NEW, TOKENIZER_SHA256, fetched
from ipiscan.chunking import chunk_tokenized, load_tokenizer, tokenize
from ipiscan.model import VARIANTS
from training.baselines import GUARD_BASE_NAME, NATIVE_THRESHOLD, guard_base_tokenizer, sha256_file
from training.convert import FP32, INT8, MODEL_FILES, TOKENIZER
from training.convert import RESULTS as CONVERSION

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval" / "results" / "gate_run_2_check.json"
FAILED = "ibr_benign"  # the 165 synthetic harmless issues


def chunk_rows(run: int, model: str, name: str) -> dict[str, list[float]]:
    rows = verify.jsonl(GATES_DIR / f"run-{run}" / model / f"{name}.jsonl")
    for row in rows:
        if row["score"] != max(row["chunk_scores"]):
            raise verify.VerifyError(f"{model}/{name}: a score is not that of the highest chunk")
    return {row["id"]: row["chunk_scores"] for row in rows}


def flagged(table: dict[str, list[float]]) -> set[str]:
    return {i for i, chunks in table.items() if max(chunks) > NATIVE_THRESHOLD}


def upstream_tokenizer() -> Any:
    """The tokenizer file of v2.3.1 as its authors published it."""
    from tokenizers import Tokenizer

    path = fetched(NEW, "tokenizer.json")
    if sha256_file(path) != TOKENIZER_SHA256:
        raise verify.VerifyError("not the tokenizer of v2.3.1")
    tokenizer = Tokenizer.from_file(str(path))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer


def files_are_the_ones_chosen() -> bool:
    """On disk now, in the package, and in what the run wrote down about itself."""
    meta = json.loads((GATES_DIR / "run-2" / "run_meta.json").read_text(encoding="utf-8"))
    wanted = {INT8: VARIANTS["int8"].sha256, FP32: VARIANTS["fp32"].sha256}
    found = {name: sha256_file(path) for name, path in MODEL_FILES.items()}
    return found == wanted and found == dict(meta["models"])


def inputs() -> dict[str, Any]:
    """What reached the model: texts, tokens and chunks of the seven sets."""
    meta = json.loads((GATES_DIR / "run-2" / "run_meta.json").read_text(encoding="utf-8"))
    shipped, upstream = load_tokenizer(TOKENIZER), upstream_tokenizer()
    run_1 = guard_base_tokenizer()
    out = {}
    for name in SETS:
        documents = load_set(name)
        rows = {m: chunk_rows(2, m, name) for m in (INT8, FP32)}
        before = chunk_rows(1, GUARD_BASE_NAME, name)
        counted: Counter[str] = Counter()
        for d in documents:
            tokens = tokenize(shipped, d.text)
            n = len(chunk_tokenized(shipped, tokens))
            counted["chunks"] += n
            counted["chunks_other_than_scored"] += any(len(r[d.id]) != n for r in rows.values())
            counted["tokens_other_than_upstream"] += tokens.ids != tokenize(upstream, d.text).ids
            old = tokens.ids != tokenize(run_1, d.text).ids
            counted["tokens_other_than_run_1"] += old
            changed = len(before[d.id]) != n
            counted["chunks_other_than_run_1"] += changed
            counted["of_these_with_the_same_tokens"] += changed and not old
        out[name] = {"documents": len(documents),
                     "texts_are_the_scored_ones": texts_digest(documents) == meta["texts_sha256"][
                         name], **counted}
    return out


def conversion() -> dict[str, Any]:
    """Could a small error of the conversion have moved a verdict of the failed gate?"""
    known = json.loads(CONVERSION.read_text(encoding="utf-8"))
    results = json.loads((ROOT / "eval" / "results" / "gates_run_2.json").read_text(
        encoding="utf-8"))
    int8, fp32 = (chunk_rows(2, m, FAILED) for m in (INT8, FP32))
    return {
        "fp32_to_pytorch_largest_gap_elsewhere": max(
            e["largest_gap"] for e in known["export_against_pytorch"]["by_set"].values()),
        "fp32_to_pytorch_largest_gap_on_v1": results["cross_check"]["max_abs_score_difference"],
        "verdicts_that_differ_on_v1": results["cross_check"]["verdicts_that_differ"],
        "fp32_nearest_to_the_threshold": min(
            abs(max(chunks) - NATIVE_THRESHOLD) for chunks in fp32.values()),
        "flagged_by_int8": len(flagged(int8)), "flagged_by_fp32": len(flagged(fp32)),
        "flagged_by_both": len(flagged(int8) & flagged(fp32))}


def versions() -> dict[str, Any]:
    """v2.2, from run 1, against v2.3.1 in fp32 on the 165, and where the flagged ones are."""
    new, old = flagged(chunk_rows(2, FP32, FAILED)), flagged(chunk_rows(1, GUARD_BASE_NAME, FAILED))
    rows = verify.jsonl(GATES_DIR / "run-2" / "sets" / f"{FAILED}.jsonl")
    return {"v2.3.1": len(new), "v2.2": len(old), "both": len(new & old),
            "by_stratum": {s: {"documents": n,
                               "v2.3.1": sum(r["id"] in new for r in rows if r["group"] == s),
                               "v2.2": sum(r["id"] in old for r in rows if r["group"] == s)}
                           for s, n in sorted(Counter(r["group"] for r in rows).items())}}


def main() -> None:
    found = {"files_are_the_ones_of_d035": files_are_the_ones_chosen(), "inputs": inputs(),
             "conversion": conversion(), "versions": versions()}
    text = json.dumps(found, indent=1, ensure_ascii=False) + "\n"
    RESULTS.write_text(text, encoding="utf-8", newline="\n")
    print(text)


if __name__ == "__main__":
    main()
