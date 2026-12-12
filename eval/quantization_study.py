"""P4: why the int8 file of PROJECT_SPEC §5 loses accuracy, and what other settings give.

    uv run python -m eval.quantization_study run        # build, score val and dev-real, time
    uv run python -m eval.quantization_study time       # time every file again, nothing else
    uv run python -m eval.quantization_study report     # numbers from the committed rows

The int8 file made with ONNX Runtime's default dynamic quantization (the setting P0 timed)
loses more than 0.01 of val AUROC, so D-003 §7 forbids it. This script measures other ways
to quantize the same fp32 file. It decides nothing: which file ships is for the project
owner (DECISIONS.md). Each round of variants was listed here before any of it was measured:
round 1 asked which part of the model loses the accuracy, round 2 whether leaving one kind
of layer in fp32 (or 4-bit blocks) keeps both the accuracy and the speed. All of them are
measured on val and dev-real only. No test set is read (CLAUDE.md).

Rows (ids and scores) go to `eval/rows/p4/quantization/<variant>/`, timings and file sizes
to `eval/results/p4_quantization_timing.json`, the summary to
`eval/results/p4_quantization.json`. Model files go to `models/p4/study/` (git-ignored).
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from training.baselines import documents_for, rows_path, write_rows
from training.build_tokenizer import TOKENIZER_JSON
from training.export_onnx import (
    FP32_ONNX,
    MAX_AUROC_DROP,
    MERGED_DIR,
    MODELS_DIR,
    ONNX_MODELS,
    SOURCE_THRESHOLD,
    OnnxScorer,
    compare,
    document_chunk_scores,
    file_hashes,
    model_files,
)
from training.export_onnx import ROWS_DIR as P4_ROWS
from training.train import P3B, run_result

ROOT = Path(__file__).resolve().parents[1]
STUDY_DIR = MODELS_DIR / "study"
ROWS_DIR = ROOT / "eval" / "rows" / "p4" / "quantization"
TIMING = ROOT / "eval" / "results" / "p4_quantization_timing.json"
RESULTS = ROOT / "eval" / "results" / "p4_quantization.json"

Builder = Callable[[Path], None]


def dynamic(**options: Any) -> Builder:
    def build(target: Path) -> None:
        from onnxruntime.quantization import QuantType, quantize_dynamic

        quantize_dynamic(str(FP32_ONNX), str(target), weight_type=QuantType.QInt8, **options)

    return build


def embeddings_then_blocks(bits: int, block_size: int) -> Builder:
    """int8 embeddings, and MatMul weights in blocks that each have their own scale."""

    def build(target: Path) -> None:
        import onnx
        from onnxruntime.quantization.matmul_nbits_quantizer import MatMulNBitsQuantizer

        halfway = target.with_name("embeddings.onnx")
        dynamic(op_types_to_quantize=["Gather"])(halfway)
        quantizer = MatMulNBitsQuantizer(
            onnx.load(str(halfway)), bits=bits, block_size=block_size, is_symmetric=True,
            accuracy_level=4,
        )
        quantizer.process()
        quantizer.model.save_model_to_file(str(target), use_external_data_format=False)
        for path in model_files(halfway):
            path.unlink()

    return build


def all_but(shape: tuple[int, int], expected: int) -> Builder:
    """The default setting, but the MatMuls with weights of this shape stay in fp32."""

    def build(target: Path) -> None:
        import onnx

        graph = onnx.load(str(FP32_ONNX), load_external_data=False).graph
        weights = {i.name for i in graph.initializer if tuple(i.dims) == shape}
        names = [
            n.name for n in graph.node if n.op_type == "MatMul" and weights & set(n.input)
        ]
        if len(names) != expected:
            raise RuntimeError(f"{len(names)} MatMuls with weights {shape}, expected {expected}")
        dynamic(nodes_to_exclude=names)(target)

    return build


# None: the file and its rows come from training/export_onnx.py, under the second name.
MADE_ALREADY = {"fp32": "onnx_fp32", "default": "onnx_int8"}
VARIANTS: dict[str, tuple[str, Builder | None]] = {
    "fp32": ("不量化", None),
    "default": ("默认动态量化（P0 用的设置）：词嵌入和 MatMul 都是 int8，每个张量一个缩放系数",
                None),
    "embeddings_only": ("只量化词嵌入，MatMul 保持 fp32",
                        dynamic(op_types_to_quantize=["Gather"])),
    "matmul_only": ("只量化 MatMul，词嵌入保持 fp32", dynamic(op_types_to_quantize=["MatMul"])),
    "per_channel": ("词嵌入和 MatMul 都是 int8，MatMul 的权重每个通道一个缩放系数",
                    dynamic(per_channel=True)),
    "per_channel_reduced": ("同上，权重只用 7 位", dynamic(per_channel=True, reduce_range=True)),
    "blocks": ("词嵌入 int8，MatMul 的权重 8 位、每 128 个一组各有缩放系数（MatMulNBits）",
               embeddings_then_blocks(8, 128)),
    # round 2
    "attention_fp32": ("默认设置，但注意力的 24 个 MatMul 保持 fp32", all_but((768, 768), 24)),
    "ffn_up_fp32": ("默认设置，但前馈升维的 12 个 MatMul 保持 fp32", all_but((768, 3072), 12)),
    "ffn_down_fp32": ("默认设置，但前馈降维的 12 个 MatMul 保持 fp32", all_but((3072, 768), 12)),
    "blocks_4bit": ("词嵌入 int8，MatMul 的权重 4 位、每 32 个一组（MatMulNBits）",
                    embeddings_then_blocks(4, 32)),
}


def model_path(variant: str) -> Path:
    made = MADE_ALREADY.get(variant)
    return ONNX_MODELS[made] if made else STUDY_DIR / variant / "model.onnx"


def headline(variant: str) -> dict[str, Any]:
    made = MADE_ALREADY.get(variant)
    entry = run_result(made, 0, P4_ROWS) if made else run_result(variant, 0, ROWS_DIR)
    result: dict[str, Any] = entry["headline"]
    return result


def time_files() -> dict[str, Any]:
    """The P0 measurement (eval/latency_spike.py) on every file. Run it on an idle machine:
    a first round, timed while the test sets were being fetched, was up to 12% slower per
    chunk."""
    from transformers import AutoTokenizer

    from eval.latency_spike import machine_info, measure

    tokenizer = AutoTokenizer.from_pretrained(str(MERGED_DIR))
    timing: dict[str, Any] = {"machine": machine_info(), "fp32_files": file_hashes(FP32_ONNX),
                              "variants": {}}
    for name in VARIANTS:
        path = model_path(name)
        measured = measure(path, name, tokenizer, threads=0, runs=50, warmup=5, doc_runs=10)
        timing["variants"][name] = asdict(measured) | {"files": file_hashes(path)}
        print(name, {k: (v.p50_ms, v.p95_ms) for k, v in measured.chunk.items()},
              {k: (v.p50_ms, v.p95_ms) for k, v in measured.document.items()}, flush=True)
    TIMING.write_text(json.dumps(timing, indent=2) + "\n", "utf-8", newline="\n")
    return timing


def run() -> None:
    from ipiguard.chunking import load_tokenizer

    tokenizer = load_tokenizer(TOKENIZER_JSON)
    for name, (_, build) in VARIANTS.items():
        path = model_path(name)
        if build is not None and not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            build(path)
        for split in ("val", "dev_real"):
            if build is None or rows_path(name, split, ROWS_DIR).exists():
                continue
            scorer = OnnxScorer(path)
            documents = documents_for(split)
            scores = [document_chunk_scores(tokenizer, scorer, d.text) for d in documents]
            write_rows(name, split, documents, scores, rows_dir=ROWS_DIR)
        head = headline(name)
        print(json.dumps({
            "variant": name,
            **{k: head[k] for k in ("val_auroc", "threshold", "val_detections",
                                    "val_false_positives", "dev_real_false_positives")},
        }), flush=True)
    time_files()


def report() -> dict[str, Any]:
    timing = json.loads(TIMING.read_text(encoding="utf-8"))
    reference = run_result("seed-1", 0, P3B.rows_dir)["headline"]
    variants = {}
    for name, (what, _) in VARIANTS.items():
        head = headline(name)
        drop = reference["val_auroc"] - head["val_auroc"]
        timed = timing["variants"][name]
        variants[name] = {
            "what": what,
            "against_pytorch": {
                split: compare(MADE_ALREADY.get(name, name), split, head["threshold"],
                               SOURCE_THRESHOLD, P4_ROWS if name in MADE_ALREADY else ROWS_DIR)
                for split in ("val", "dev_real")
            },
            "val_auroc_drop": drop,
            "auroc_drop_allowed": drop <= MAX_AUROC_DROP,
            "headline": head,
            "megabytes": timed["file_mb"],
            "chunk_p95_ms": {k: v["p95_ms"] for k, v in timed["chunk"].items()},
            "document_p95_ms": {k: v["p95_ms"] for k, v in timed["document"].items()},
        }
    return {"pytorch": reference, "max_auroc_drop": MAX_AUROC_DROP, "variants": variants}


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("run", "time", "report"))
    args = parser.parse_args()
    if args.command == "run":
        run()
    elif args.command == "time":
        time_files()
    RESULTS.write_text(
        json.dumps(report(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {RESULTS.name}")


if __name__ == "__main__":
    main()
