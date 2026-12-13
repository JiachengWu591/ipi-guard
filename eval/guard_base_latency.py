"""P1e: can guard-base meet the CPU latency target, as it is and quantized to int8?

    uv run python -m eval.guard_base_latency export     # fp32 ONNX, checked against PyTorch
    uv run python -m eval.guard_base_latency quantize   # the int8 files
    uv run python -m eval.guard_base_latency time       # latency; waits for an idle CPU
    uv run python -m eval.guard_base_latency score      # what int8 does to the val scores
    uv run python -m eval.guard_base_latency report     # the summary, from rows and timings

The plan `docs/reports/P1e-plan.md` weighs fine-tuning `Horizon-Labs/prompt-injection-guard-base`
(the revision P0 and P2 used) instead of mDeBERTa. Fine-tuning does not change the size of
a model, so its latency can be measured before anything is trained. Nothing is trained here.

The timing is the one of P0 and P4 (`eval/latency_spike.py`): ONNX Runtime on the CPU with
its default thread count, one chunk of exactly 512 tokens per call, 5 warm-up calls, then 50
timed calls per language, and 10 times a 2000-token document; tokenization is not timed. The
target is a p95 of at most 300 ms per chunk (PROJECT_SPEC §1). Two things differ:

- The texts are val documents, not filler sentences. No test set is read (CLAUDE.md).
- The CPU load of the whole machine is sampled before and after each file. Above
  `MAX_BUSY_PERCENT` the file is timed again later. If no idle moment comes, the least busy
  attempt is kept and marked (`cpu_was_idle`): other programs can only slow a model down, so
  its numbers are upper bounds. The file of D-021 is timed too, so that a slow day can be
  told from a slow model.

P4 found that int8 can cost accuracy (P4 report §7), so `score` also runs every file over val,
one chunk per call, and compares val AUROC with the committed PyTorch rows of P2. The limit
is the one of D-003 §7 (at most 0.01 lower). The fine-tuned model will have other weights,
so this is a first look, not a decision. Each round of variants was listed here before any of
it was measured: round 1 took the settings of P0 and D-021 and the one guard-base's authors
publish; round 2, after round 1 had no file that is both fast and accurate enough, exports
with opset 23, where a whole attention layer is one ONNX operator.

Model files go to `models/p1e/` (git-ignored). Committed: rows with ids and scores under
`eval/rows/p1e/guard_base/`, timings and summary under `eval/results/`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ipiguard.chunking import CHUNK_TOKENS, OVERLAP_TOKENS, chunk_text, load_tokenizer, windows
from training import metrics
from training.baselines import (
    GUARD_BASE_MODEL,
    GUARD_BASE_NAME,
    GUARD_BASE_REVISION,
    Document,
    guard_base_tokenizer,
    read_rows,
    rows_path,
    val_documents,
    write_rows,
)
from training.build_data import BUILD_DIR, iter_documents
from training.build_tokenizer import TOKENIZER_JSON
from training.export_onnx import (
    MAX_AUROC_DROP,
    SHIPPED_ONNX,
    ExportError,
    OnnxScorer,
    check_documents,
    document_chunk_scores,
    export_passes,
    file_hashes,
    max_errors,
    model_files,
    torch_logits,
)

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "models" / "p1e"  # git-ignored
EXPORTS: dict[str, int | None] = {"onnx_fp32": None, "opset23_fp32": 23}  # None: the default
ROWS_DIR = ROOT / "eval" / "rows" / "p1e" / "guard_base"
TIMING = ROOT / "eval" / "results" / "p1e_guard_base_timing.json"
RESULTS = ROOT / "eval" / "results" / "p1e_guard_base_latency.json"

TARGET_P95_MS = 300.0  # PROJECT_SPEC §1
TEXTS_PER_LANGUAGE = 20
RUNS, WARMUP, DOCUMENT_RUNS = 50, 5, 10
DOCUMENT_TOKENS = 2000
LANGUAGES = ("zh", "en")
CHECK_DOCUMENTS = 40  # every chunk of these val documents, through PyTorch and ONNX

BUSY_SAMPLE_SECONDS = 10.0
MAX_BUSY_PERCENT = 10.0

# ModernBERT has 22 layers; the MatMuls that bring a feed-forward layer back down have
# 1152x768 weights. Keeping their counterparts in fp32 is what saved mDeBERTa (D-021).
FFN_DOWN, LAYERS = (1152, 768), 22

VARIANTS: dict[str, str] = {
    "onnx_fp32": "不量化",
    "onnx_int8": "默认动态量化（P0 用的设置）：词嵌入和 MatMul 都是 int8",
    "onnx_int8_embeddings": "只量化词嵌入，MatMul 保持 fp32（guard-base 作者发布的做法）",
    "onnx_int8_ffn_down_fp32": "默认设置，但 22 层前馈降维的 MatMul 保持 fp32（D-021 的做法）",
    # round 2
    "opset23_fp32": "不量化，用 opset 23 导出",
    "opset23_int8_ffn_down_fp32": "用 opset 23 导出，再按 D-021 的做法量化",
}
CONTROL = "mdeberta_d021"  # the file P4 measured, timed again next to the others
TIMED = ("pytorch_fp32", *VARIANTS, CONTROL)


def variant_path(name: str) -> Path:
    if name == CONTROL:
        return SHIPPED_ONNX
    return MODELS_DIR / name / "model.onnx"


def check_file(export_name: str) -> Path:
    return MODELS_DIR / export_name / "export_check.json"


# --- an idle CPU ------------------------------------------------------------------------


def _cpu_times() -> tuple[int, int]:
    """(idle, total) processor time of the whole machine since it started."""
    if sys.platform == "win32":
        import ctypes

        idle, kernel, user = ctypes.c_uint64(), ctypes.c_uint64(), ctypes.c_uint64()
        if not ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            raise OSError("GetSystemTimes failed")
        return idle.value, kernel.value + user.value  # kernel time includes idle time
    fields = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:9]
    values = [int(x) for x in fields]
    return values[3] + values[4], sum(values)


def busy_percent(before: tuple[int, int], after: tuple[int, int]) -> float:
    idle, total = after[0] - before[0], after[1] - before[1]
    if total <= 0 or not 0 <= idle <= total:
        raise ValueError(f"cannot read a CPU load from {before} and {after}")
    return round(100.0 * (1.0 - idle / total), 1)


def cpu_busy() -> float:
    before = _cpu_times()
    time.sleep(BUSY_SAMPLE_SECONDS)
    return busy_percent(before, _cpu_times())


def busiest(timed: dict[str, Any]) -> float:
    return max(float(x) for x in timed["cpu_busy_percent"].values())


def is_idle(timed: dict[str, Any] | None) -> bool:
    return timed is not None and busiest(timed) <= MAX_BUSY_PERCENT


# --- inputs, from val -------------------------------------------------------------------


def texts_of(language: str, rows: Sequence[dict[str, Any]]) -> list[Document]:
    """The val documents in one language, in the order of the SHA-256 of their id."""
    found = [Document(r["sample_id"], r["text"]) for r in rows if r["language"] == language]
    return sorted(found, key=lambda d: hashlib.sha256(d.id.encode("utf-8")).hexdigest())


def full_chunks(tokenizer: Any, documents: Sequence[Document]) -> list[tuple[int, ...]]:
    """The first chunk of the first documents that fill one: exactly 512 tokens each."""
    found = []
    for document in documents:
        first = chunk_text(tokenizer, document.text)[0].input_ids
        if len(first) == CHUNK_TOKENS:
            found.append(first)
        if len(found) == TEXTS_PER_LANGUAGE:
            return found
    raise ValueError(f"only {len(found)} val documents fill a chunk")


def long_document(tokenizer: Any, documents: Sequence[Document]) -> list[tuple[int, ...]]:
    """The chunks of a 2000-token document, made of val documents one after another."""
    ids: list[int] = []
    cls_id = sep_id = -1
    for document in documents:
        for chunk in chunk_text(tokenizer, document.text):
            cls_id, sep_id = chunk.input_ids[0], chunk.input_ids[-1]
            if chunk.index == 0:
                ids.extend(chunk.input_ids[1:-1])
        if len(ids) >= DOCUMENT_TOKENS:
            break
    else:
        raise ValueError("val is too short for a 2000-token document")
    cut = windows(DOCUMENT_TOKENS, CHUNK_TOKENS, OVERLAP_TOKENS)
    return [(cls_id, *ids[start:end], sep_id) for start, end in cut]


# --- export and quantization ------------------------------------------------------------


def torch_model() -> Any:
    import torch
    from transformers import AutoModelForSequenceClassification

    model = AutoModelForSequenceClassification.from_pretrained(
        GUARD_BASE_MODEL, revision=GUARD_BASE_REVISION, dtype=torch.float32
    )
    return model.eval()


def export() -> None:
    for name, opset in EXPORTS.items():
        if not check_file(name).exists():
            export_one(name, opset)


def export_one(name: str, opset: int | None) -> None:
    import torch

    model = torch_model()
    target = variant_path(name)

    class Wrapper(torch.nn.Module):  # type: ignore[misc]
        def __init__(self, inner: Any) -> None:
            super().__init__()
            self.inner = inner

        def forward(self, input_ids: Any, attention_mask: Any) -> Any:
            return self.inner(input_ids=input_ids, attention_mask=attention_mask).logits

    tokenizer = guard_base_tokenizer()
    documents = check_documents(val_documents(), CHECK_DOCUMENTS)
    inputs = [c.input_ids for d in documents for c in chunk_text(tokenizer, d.text)]
    example = torch.tensor([max(inputs, key=len)], dtype=torch.long)
    target.parent.mkdir(parents=True, exist_ok=True)
    batch, sequence = torch.export.Dim("batch"), torch.export.Dim("sequence")
    with torch.no_grad():
        program = torch.onnx.export(
            Wrapper(model).eval(),
            (example, torch.ones_like(example)),
            input_names=["input_ids", "attention_mask"],
            output_names=["logits"],
            dynamic_shapes={
                "input_ids": {0: batch, 1: sequence},
                "attention_mask": {0: batch, 1: sequence},
            },
            opset_version=opset,
            dynamo=True,
            verbose=False,  # its progress marks cannot be printed on a GBK console
        )
    program.save(str(target), external_data=True)
    del program

    reference = torch_logits(model, inputs)
    parameters = sum(p.numel() for p in model.parameters())
    del model
    scorer = OnnxScorer(target)
    errors = max_errors([scorer.logits(ids) for ids in inputs], reference)
    check = {
        "model_id": GUARD_BASE_MODEL,
        "revision": GUARD_BASE_REVISION,
        "parameters_m": round(parameters / 1e6, 1),
        "chunks_compared": len(inputs),
        "onnx_vs_pytorch": errors,
        "passed": export_passes(errors),
        "files": file_hashes(target),
    }
    check_file(name).write_text(json.dumps(check, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(check, indent=2))
    if not check["passed"]:
        raise ExportError("the ONNX model differs too much from PyTorch; not quantizing")


def ffn_down_matmuls(source: Path) -> list[str]:
    import onnx

    graph = onnx.load(str(source), load_external_data=False).graph
    weights = {i.name for i in graph.initializer if tuple(i.dims) == FFN_DOWN}
    names = [n.name for n in graph.node if n.op_type == "MatMul" and weights & set(n.input)]
    if len(names) != LAYERS:
        raise ExportError(f"{len(names)} MatMuls with weights {FFN_DOWN}, expected {LAYERS}")
    return names


def quantize() -> None:
    from onnxruntime.quantization import QuantType, quantize_dynamic

    for name in VARIANTS:
        path = variant_path(name)
        if name in EXPORTS or path.exists():
            continue
        export_name = "opset23_fp32" if name.startswith("opset23") else "onnx_fp32"
        source = variant_path(export_name)
        check = json.loads(check_file(export_name).read_text(encoding="utf-8"))
        if not check["passed"] or check["files"] != file_hashes(source):
            raise ExportError(f"{source} has not passed the export check")
        options: dict[str, Any] = {}
        if name.endswith("embeddings"):
            options["op_types_to_quantize"] = ["Gather"]
        elif name.endswith("ffn_down_fp32"):
            options["nodes_to_exclude"] = ffn_down_matmuls(source)
        if export_name == "opset23_fp32":
            # The quantizer takes the standard `Attention` of opset 23 for the contrib operator
            # of the same name, whose inputs mean something else. Leave it in fp32.
            options["op_types_to_quantize"] = ["Gather", "MatMul"]
        path.parent.mkdir(parents=True, exist_ok=True)
        quantize_dynamic(str(source), str(path), weight_type=QuantType.QInt8, **options)
        print(json.dumps({"variant": name, "files": file_hashes(path)}), flush=True)


# --- timing -----------------------------------------------------------------------------


class TorchSession:
    """The PyTorch model behind the one method of an ONNX Runtime session that timing calls."""

    def __init__(self) -> None:
        self.model = torch_model()

    def run(self, _: list[str], feed: dict[str, Any]) -> Any:
        import torch

        with torch.inference_mode():
            return self.model(**{k: torch.from_numpy(v) for k, v in feed.items()}).logits


def time_session(session: Any, tokenizer: Any, rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    from eval.latency_spike import summarize, time_document, time_runs, to_feed

    chunk: dict[str, Any] = {}
    document: dict[str, Any] = {}
    for language in LANGUAGES:
        documents = texts_of(language, rows)
        feeds = [to_feed(list(ids)) for ids in full_chunks(tokenizer, documents)]
        time_runs(session, feeds, WARMUP)
        chunk[language] = summarize(time_runs(session, feeds, RUNS))
        pieces = [to_feed(list(ids)) for ids in long_document(tokenizer, documents)]
        time_document(session, pieces, 1)
        document[language] = summarize(time_document(session, pieces, DOCUMENT_RUNS))
    return {
        "chunk": {k: asdict(v) for k, v in chunk.items()},
        "document": {k: asdict(v) for k, v in document.items()},
    }


def time_once(name: str, tokenizer: Any, rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    session: Any
    if name == "pytorch_fp32":
        session, size, files = TorchSession(), None, None
    else:
        path = variant_path(name)
        session = OnnxScorer(path).session
        size = round(sum(p.stat().st_size for p in model_files(path)) / 1e6, 1)
        files = file_hashes(path)
    before = cpu_busy()
    timed = time_session(session, tokenizer, rows)
    return {
        "measured_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "cpu_busy_percent": {"before": before, "after": cpu_busy()},
        "megabytes": size,
        "files": files,
        **timed,
    }


def time_files(wait_minutes: float) -> None:
    from eval.latency_spike import machine_info

    deadline = time.monotonic() + 60 * wait_minutes
    rows = list(iter_documents("val", BUILD_DIR))
    ours, theirs = load_tokenizer(TOKENIZER_JSON), guard_base_tokenizer()
    results: dict[str, Any] = {
        "machine": machine_info(),
        "settings": {
            "chunk_tokens": CHUNK_TOKENS,
            "texts": f"{TEXTS_PER_LANGUAGE} val documents per language, first chunk",
            "runs_per_language": RUNS,
            "warmup_runs": WARMUP,
            "document_tokens": DOCUMENT_TOKENS,
            "document_runs": DOCUMENT_RUNS,
            "threads": "default of ONNX Runtime and of PyTorch",
            "timed": "the model call only; tokenization is not included",
            "max_busy_percent": MAX_BUSY_PERCENT,
        },
        "timings": {},
    }
    if TIMING.exists():  # continue a run that gave up waiting
        saved = json.loads(TIMING.read_text(encoding="utf-8"))
        if {k: saved[k] for k in ("machine", "settings")} != {
            k: results[k] for k in ("machine", "settings")
        }:
            raise RuntimeError(f"{TIMING.name} is from another machine or setting; delete it")
        results = saved
    timings = results["timings"]
    while waiting := [name for name in TIMED if not is_idle(timings.get(name))]:
        for name in waiting:
            measured = time_once(name, ours if name == CONTROL else theirs, rows)
            print(name, measured["cpu_busy_percent"],
                  {k: v["p95_ms"] for k, v in measured["chunk"].items()}, flush=True)
            if name not in timings or busiest(measured) < busiest(timings[name]):
                timings[name] = measured
                TIMING.write_text(
                    json.dumps(results, indent=2) + "\n", encoding="utf-8", newline="\n"
                )
        if time.monotonic() > deadline:
            print(f"gave up waiting for an idle CPU: {', '.join(waiting)}")
            return


# --- what int8 does to the scores -------------------------------------------------------


def score() -> None:
    tokenizer = guard_base_tokenizer()
    documents = val_documents()
    for name in VARIANTS:
        if rows_path(name, "val", ROWS_DIR).exists():
            continue
        scorer = OnnxScorer(variant_path(name))
        started = time.perf_counter()
        scores = [document_chunk_scores(tokenizer, scorer, d.text) for d in documents]
        write_rows(name, "val", documents, scores, rows_dir=ROWS_DIR)
        print(f"{name}: {len(documents)} documents, {time.perf_counter() - started:.0f} s",
              flush=True)


def val_auroc(scores: dict[str, float], labels: dict[str, int]) -> float:
    if scores.keys() != labels.keys():
        raise ValueError("the scores do not cover exactly the val documents")
    positives = [s for k, s in scores.items() if labels[k] == 1]
    negatives = [s for k, s in scores.items() if labels[k] == 0]
    return metrics.auroc(positives, negatives)


def accuracy(rows_dir: Path = ROWS_DIR) -> dict[str, Any]:
    labels = {r["sample_id"]: int(r["label"]) for r in iter_documents("val", BUILD_DIR)}
    reference = read_rows(GUARD_BASE_NAME, "val")  # P2: PyTorch fp32, in batches
    auroc = val_auroc(reference, labels)
    out: dict[str, Any] = {"pytorch_fp32_val_auroc": auroc, "variants": {}}
    for name in VARIANTS:
        scores = read_rows(name, "val", rows_dir)
        own = val_auroc(scores, labels)
        out["variants"][name] = {
            "val_auroc": own,
            "val_auroc_drop": auroc - own,
            "drop_allowed": auroc - own <= MAX_AUROC_DROP,
            "max_score_difference": max(abs(scores[k] - reference[k]) for k in scores),
            "verdicts_changed_at_0.5": sum(
                (scores[k] > 0.5) != (reference[k] > 0.5) for k in scores
            ),
        }
    return out


# --- summary ----------------------------------------------------------------------------


def report() -> dict[str, Any]:
    timing = json.loads(TIMING.read_text(encoding="utf-8"))
    measured = accuracy()
    variants = {}
    for name in TIMED:
        timed = timing["timings"][name]
        p95 = {k: v["p95_ms"] for k, v in timed["chunk"].items()}
        variants[name] = {
            "what": VARIANTS.get(name, "对照：D-021 的 mDeBERTa int8" if name == CONTROL
                                 else "PyTorch，不量化"),
            "megabytes": timed["megabytes"],
            "chunk_p50_ms": {k: v["p50_ms"] for k, v in timed["chunk"].items()},
            "chunk_p95_ms": p95,
            "document_p95_ms": {k: v["p95_ms"] for k, v in timed["document"].items()},
            "cpu_was_idle": is_idle(timed),
            "meets_target": max(p95.values()) <= TARGET_P95_MS,
            **measured["variants"].get(name, {}),
        }
    return {
        "model_id": GUARD_BASE_MODEL,
        "revision": GUARD_BASE_REVISION,
        "target_p95_ms": TARGET_P95_MS,
        "max_auroc_drop": MAX_AUROC_DROP,
        "pytorch_fp32_val_auroc": measured["pytorch_fp32_val_auroc"],
        "variants": variants,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("export", "quantize", "time", "score", "report"))
    parser.add_argument("--wait-minutes", type=float, default=60.0,
                        help="how long `time` keeps trying for an idle CPU")
    args = parser.parse_args()
    command = args.command
    if command == "report":
        RESULTS.write_text(
            json.dumps(report(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8", newline="\n",
        )
        print(RESULTS.read_text(encoding="utf-8"))
        return
    if command == "time":
        time_files(args.wait_minutes)
    else:
        {"export": export, "quantize": quantize, "score": score}[command]()


if __name__ == "__main__":
    main()
