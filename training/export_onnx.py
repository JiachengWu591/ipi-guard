"""P4: merge the final adapter, export it to ONNX, quantize it to int8, measure both on val.

    uv run python -m training.export_onnx merge       # adapter + base -> one PyTorch model
    uv run python -m training.export_onnx export      # -> fp32 ONNX, checked against PyTorch
    uv run python -m training.export_onnx quantize    # -> int8, only if the check passed
    uv run python -m training.export_onnx score --model onnx_int8   # val and dev-real rows
    uv run python -m training.export_onnx report      # numbers and thresholds, from the rows

The model is the one DECISIONS.md D-020 names (P3b seed 1). Steps, in this order
(CLAUDE.md "known pitfalls", PROJECT_SPEC §4.6, D-003):

1. `merge`: the LoRA adapter is merged into the base weights (`merge_and_unload`) and saved
   as an ordinary transformers model with the tokenizer of D-010.
2. `export`: ONNX fp32. The same 200 val documents (every chunk of them) go through the
   merged PyTorch model, the unmerged adapter model and ONNX Runtime, all on the CPU. The
   export passes if ONNX stays within `MAX_LOGIT_ERROR` and `MAX_PROBABILITY_ERROR` of the
   merged PyTorch model. The limits were written here before the first export.
3. `quantize`: int8 dynamic quantization of the fp32 file. Refused unless step 2 passed.
4. `score`: every val and dev-real document, cut by `ipiguard.chunking`, one chunk per call,
   no padding, softmax in float64 (D-003 §7), with ONNX Runtime on the CPU.
5. `report`: val AUROC against the PyTorch model, detections and false positives at the
   threshold each file gets from the rule of D-003 §5, and whether int8 may be used
   (val AUROC at most 0.01 below the PyTorch model, D-003 §7).

Model files go to `models/p4/` (git-ignored). Committed: rows with ids and scores under
`eval/rows/p4/` and `eval/results/p4_export.json`. No test set is read here (CLAUDE.md).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ipiguard.chunking import chunk_text, load_tokenizer
from training import metrics
from training.baselines import (
    Document,
    common_meta,
    documents_for,
    read_rows,
    rows_path,
    sha256_file,
    version,
    write_meta,
    write_rows,
)
from training.build_data import BUILD_DIR
from training.build_tokenizer import TOKENIZER_JSON
from training.real_text import IDS_DIR
from training.train import P3B, POSITIVE, load_adapter, run_result

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "models" / "p4"  # git-ignored
ROWS_DIR = ROOT / "eval" / "rows" / "p4"
RESULTS = ROOT / "eval" / "results" / "p4_export.json"

# D-020
SOURCE_RUN = "seed-1"
SOURCE_ADAPTER = P3B.models_dir / SOURCE_RUN / "adapter"
SOURCE_ADAPTER_SHA256 = "14775039a885643595eed39f887e7605474a79b11c4e7f388acbff44b9f729fd"
SOURCE_THRESHOLD = 0.9746152668629553

MERGED_DIR = MODELS_DIR / "pytorch"
FP32_ONNX = MODELS_DIR / "onnx_fp32" / "model.onnx"
INT8_ONNX = MODELS_DIR / "onnx_int8" / "model.onnx"
ONNX_MODELS = {"onnx_fp32": FP32_ONNX, "onnx_int8": INT8_ONNX}
CHECK_FILE = MODELS_DIR / "export_check.json"

CHECK_DOCUMENTS = 200  # IMPLEMENTATION_PROMPTS "P4", step 1
MAX_LOGIT_ERROR = 1e-3
MAX_PROBABILITY_ERROR = 1e-4
MAX_AUROC_DROP = 0.01  # PROJECT_SPEC §4.6: more than this and int8 is not used


class ExportError(RuntimeError):
    """The export cannot be trusted. Nothing later in the pipeline may run on it."""


# --- files ------------------------------------------------------------------------------


def model_files(path: Path) -> list[Path]:
    """The ONNX file and, for a model saved with external data, the weights next to it."""
    files = sorted(p for p in path.parent.glob(path.name + "*") if p.is_file())
    if path not in files:
        raise ExportError(f"no model at {path}")
    return files


def file_hashes(path: Path) -> dict[str, str]:
    return {p.name: sha256_file(p) for p in model_files(path)}


def check_documents(documents: Sequence[Document], n: int = CHECK_DOCUMENTS) -> list[Document]:
    """The first n documents in the order of the SHA-256 of their id."""
    if len(documents) < n:
        raise ExportError(f"{len(documents)} documents, {n} needed for the export check")
    return sorted(documents, key=lambda d: hashlib.sha256(d.id.encode("utf-8")).hexdigest())[:n]


# --- scoring with ONNX Runtime ----------------------------------------------------------


def injection_probability(logits: Sequence[float]) -> float:
    """Softmax over the two classes in float64; refuses anything that is not a number."""
    if len(logits) != 2:
        raise ExportError(f"expected two logits, got {len(logits)}")
    benign, injection = (float(x) for x in logits)
    if not (math.isfinite(benign) and math.isfinite(injection)):
        raise ExportError(f"the model returned {logits!r}")
    top = max(benign, injection)
    weights = math.exp(benign - top), math.exp(injection - top)
    return weights[POSITIVE] / (weights[0] + weights[1])


class OnnxScorer:
    """One chunk per call, no padding: the way the product will score."""

    def __init__(self, path: Path, threads: int = 0) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if threads:
            options.intra_op_num_threads = threads
        self.session = ort.InferenceSession(
            str(path), options, providers=["CPUExecutionProvider"]
        )

    def logits(self, input_ids: Sequence[int]) -> list[float]:
        import numpy as np

        ids = np.asarray([list(input_ids)], dtype=np.int64)
        out = self.session.run(["logits"], {"input_ids": ids, "attention_mask": np.ones_like(ids)})
        return [float(x) for x in out[0][0]]

    def __call__(self, inputs: Sequence[tuple[int, ...]]) -> list[float]:
        return [injection_probability(self.logits(ids)) for ids in inputs]


def document_chunk_scores(tokenizer: Any, scorer: Any, text: str) -> list[float]:
    return [float(s) for s in scorer([c.input_ids for c in chunk_text(tokenizer, text)])]


# --- steps ------------------------------------------------------------------------------


def merge() -> None:
    adapter_file = SOURCE_ADAPTER / "adapter_model.safetensors"
    digest = sha256_file(adapter_file)
    if digest != SOURCE_ADAPTER_SHA256:
        raise ExportError(f"{adapter_file} is not the adapter of D-020 (SHA-256 {digest})")
    model = load_adapter(SOURCE_ADAPTER).merge_and_unload()
    MERGED_DIR.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(MERGED_DIR))
    for path in sorted(TOKENIZER_JSON.parent.glob("*.json")):
        shutil.copyfile(path, MERGED_DIR / path.name)
    print(json.dumps({"merged": file_hashes(MERGED_DIR / "model.safetensors")}))


def merged_model() -> Any:
    import torch
    from transformers import AutoModelForSequenceClassification

    model = AutoModelForSequenceClassification.from_pretrained(str(MERGED_DIR), dtype=torch.float32)
    return model.eval()


def torch_logits(model: Any, inputs: Sequence[tuple[int, ...]]) -> list[list[float]]:
    import torch

    out = []
    with torch.inference_mode():
        for ids in inputs:
            input_ids = torch.tensor([ids], dtype=torch.long)
            logits = model(input_ids=input_ids, attention_mask=torch.ones_like(input_ids)).logits
            out.append([float(x) for x in logits[0]])
    return out


def max_errors(
    first: Sequence[Sequence[float]], second: Sequence[Sequence[float]]
) -> dict[str, float]:
    """The largest absolute difference between two lists of logit pairs, as logits and as
    the probability of the injection class."""
    pairs = list(zip(first, second, strict=True))
    if not pairs:
        raise ExportError("nothing was compared")
    return {
        "logit": max(abs(x - y) for a, b in pairs for x, y in zip(a, b, strict=True)),
        "probability": max(
            abs(injection_probability(a) - injection_probability(b)) for a, b in pairs
        ),
    }


def export_passes(errors: dict[str, float]) -> bool:
    return (
        errors["logit"] <= MAX_LOGIT_ERROR and errors["probability"] <= MAX_PROBABILITY_ERROR
    )


def export() -> None:
    import torch

    model = merged_model()

    class Wrapper(torch.nn.Module):  # type: ignore[misc]
        def __init__(self, inner: Any) -> None:
            super().__init__()
            self.inner = inner

        def forward(self, input_ids: Any, attention_mask: Any) -> Any:
            return self.inner(input_ids=input_ids, attention_mask=attention_mask).logits

    tokenizer = load_tokenizer(TOKENIZER_JSON)
    documents = check_documents(documents_for("val"))
    inputs = [c.input_ids for d in documents for c in chunk_text(tokenizer, d.text)]
    longest = max(inputs, key=len)
    example = torch.tensor([longest], dtype=torch.long)
    FP32_ONNX.parent.mkdir(parents=True, exist_ok=True)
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
            dynamo=True,
            verbose=False,  # its progress marks cannot be printed on a GBK console
        )
    program.save(str(FP32_ONNX), external_data=True)
    del program

    merged = torch_logits(model, inputs)
    del model
    adapter = torch_logits(load_adapter(SOURCE_ADAPTER), inputs)
    scorer = OnnxScorer(FP32_ONNX)
    onnx = [scorer.logits(ids) for ids in inputs]
    onnx_error = max_errors(onnx, merged)
    check = {
        "documents": len(documents),
        "selection": "val documents in the order of the SHA-256 of their id",
        "chunks": len(inputs),
        "device": "cpu",
        "limits": {"logit": MAX_LOGIT_ERROR, "probability": MAX_PROBABILITY_ERROR},
        "onnx_fp32_vs_merged_pytorch": onnx_error,
        "merged_vs_unmerged_adapter_pytorch": max_errors(merged, adapter),
        "passed": export_passes(onnx_error),
        "files": file_hashes(FP32_ONNX),
    }
    CHECK_FILE.write_text(json.dumps(check, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(check, indent=2))
    if not check["passed"]:
        raise ExportError("the ONNX model differs too much from PyTorch; not quantizing")


def quantize() -> None:
    from onnxruntime.quantization import QuantType, quantize_dynamic

    check = json.loads(CHECK_FILE.read_text(encoding="utf-8"))
    if not check["passed"] or check["files"] != file_hashes(FP32_ONNX):
        raise ExportError(f"{FP32_ONNX} has not passed the export check")
    INT8_ONNX.parent.mkdir(parents=True, exist_ok=True)
    quantize_dynamic(str(FP32_ONNX), str(INT8_ONNX), weight_type=QuantType.QInt8)
    megabytes = {n: round(sum(p.stat().st_size for p in model_files(f)) / 1e6, 1)
                 for n, f in ONNX_MODELS.items()}
    print(json.dumps({"files": file_hashes(INT8_ONNX), "megabytes": megabytes}))


def score(name: str) -> None:
    path = ONNX_MODELS[name]
    tokenizer = load_tokenizer(TOKENIZER_JSON)
    scorer = OnnxScorer(path)
    started = time.perf_counter()
    counts = {}
    for split in ("val", "dev_real"):
        documents = documents_for(split)
        scores = [document_chunk_scores(tokenizer, scorer, d.text) for d in documents]
        write_rows(name, split, documents, scores, rows_dir=ROWS_DIR)
        counts[split] = {"documents": len(documents), "chunks": sum(len(s) for s in scores)}
    meta = common_meta() | {
        "model": name,
        "files": file_hashes(path),
        "megabytes": round(sum(p.stat().st_size for p in model_files(path)) / 1e6, 1),
        "adapter_sha256": SOURCE_ADAPTER_SHA256,
        "tokenizer_json_sha256": sha256_file(TOKENIZER_JSON),
        "score": "each chunk alone, no padding, softmax in float64",
        "device": "cpu (ONNX Runtime CPUExecutionProvider)",
        "counts": counts,
        "seconds": round(time.perf_counter() - started, 1),
        "packages": {p: version(p) for p in ("onnx", "onnxruntime", "torch", "tokenizers")},
    }
    if name == "onnx_int8":
        meta["quantization"] = "onnxruntime quantize_dynamic, weight_type QInt8, other defaults"
    write_meta(name, meta, rows_dir=ROWS_DIR)
    print(json.dumps({"model": name, "counts": counts, "seconds": meta["seconds"]}))


# --- numbers ----------------------------------------------------------------------------


def chunk_scores_of(name: str, split: str, rows_dir: Path) -> dict[str, list[float]]:
    rows = [
        json.loads(line)
        for line in rows_path(name, split, rows_dir).read_text(encoding="utf-8").splitlines()
    ]
    return {row["id"]: row["chunk_scores"] for row in rows}


def compare(
    name: str, split: str, threshold: float, reference_threshold: float, rows_dir: Path = ROWS_DIR
) -> dict[str, Any]:
    """One ONNX file against the PyTorch model of D-020, on the same documents: the largest
    chunk score difference and how many documents change sides, each model at its own
    threshold."""
    ours = chunk_scores_of(name, split, rows_dir)
    theirs = chunk_scores_of(SOURCE_RUN, split, P3B.rows_dir)
    if set(ours) != set(theirs):
        raise ExportError(f"{name}/{split}: the documents differ from the PyTorch rows")
    differences = [
        abs(a - b) for key in ours for a, b in zip(ours[key], theirs[key], strict=True)
    ]
    sides = [
        (max(ours[key]) > threshold, max(theirs[key]) > reference_threshold) for key in ours
    ]
    return {
        "max_abs_chunk_score_difference": max(differences),
        "mean_abs_chunk_score_difference": sum(differences) / len(differences),
        "flagged_by_both": sum(a and b for a, b in sides),
        "flagged_only_by_this_file": sum(a and not b for a, b in sides),
        "flagged_only_by_pytorch": sum(b and not a for a, b in sides),
    }


def report(
    resamples: int = metrics.BOOTSTRAP_RESAMPLES,
    rows_dir: Path = ROWS_DIR,
    build_dir: Path = BUILD_DIR,
    ids_dir: Path = IDS_DIR,
) -> dict[str, Any]:
    """Every number of the val measurement, from committed rows only."""
    reference = run_result(SOURCE_RUN, resamples, P3B.rows_dir, build_dir, ids_dir)
    if reference["headline"]["threshold"] != SOURCE_THRESHOLD:
        raise ExportError("the PyTorch rows do not give the threshold of D-020")
    models: dict[str, Any] = {"pytorch": reference}
    for name in ONNX_MODELS:
        entry = run_result(name, resamples, rows_dir, build_dir, ids_dir)
        meta = json.loads((rows_dir / name / "run_meta.json").read_text(encoding="utf-8"))
        threshold = entry["headline"]["threshold"]
        drop = reference["headline"]["val_auroc"] - entry["headline"]["val_auroc"]
        at_pytorch = {
            split: sum(
                s > SOURCE_THRESHOLD for s in read_rows(name, split, rows_dir).values()
            )
            for split in ("val", "dev_real")
        }
        models[name] = entry | {
            "files": meta["files"],
            "megabytes": meta["megabytes"],
            "val_auroc_drop": drop,
            "auroc_drop_allowed": drop <= MAX_AUROC_DROP,
            "flagged_at_the_pytorch_threshold": at_pytorch,
            "against_pytorch": {
                split: compare(name, split, threshold, SOURCE_THRESHOLD, rows_dir)
                for split in ("val", "dev_real")
            },
        }
    previous = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    check = (
        json.loads(CHECK_FILE.read_text(encoding="utf-8"))
        if CHECK_FILE.exists()
        else previous.get("export_check")
    )
    return {
        "decision": "D-020; thresholds by D-003 section 5, int8 by D-003 section 7",
        "adapter_sha256": SOURCE_ADAPTER_SHA256,
        "export_check": check,
        "models": models,
        "int8_may_be_used": models["onnx_int8"]["auroc_drop_allowed"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("step", choices=["merge", "export", "quantize", "score", "report"])
    parser.add_argument("--model", choices=sorted(ONNX_MODELS))
    args = parser.parse_args()
    if args.step == "score":
        if args.model is None:
            parser.error("score needs --model")
        score(args.model)
    elif args.step == "report":
        result = report()
        RESULTS.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(json.dumps({k: v["headline"] for k, v in result["models"].items()}, indent=2))
        print("int8 may be used:", result["int8_may_be_used"])
    else:
        {"merge": merge, "export": export, "quantize": quantize}[args.step]()


if __name__ == "__main__":
    main()
