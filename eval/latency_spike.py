"""P0 latency spike: can either candidate base model meet the CPU latency target?

    uv run python eval/latency_spike.py

For each candidate (Qwen/Qwen3-0.6B and microsoft/mdeberta-v3-base) this script

1. loads the base model with an *untrained* two-class head,
2. exports it to ONNX and checks the ONNX output against PyTorch,
3. makes an int8 dynamically quantized copy,
4. times both on this machine's CPU with ONNX Runtime:
   - per chunk: 20 Chinese and 20 English inputs of exactly 512 tokens, warm-up
     first, then 50 timed runs per language, reporting p50 and p95;
   - per document: one 2000-token document cut into 512-token chunks with 128
     tokens of overlap, timed as the total over its chunks.

Only latency is measured. The heads are untrained, so the scores mean nothing.

Exported models go to models/spike/ (git-ignored) and are reused on the next run;
pass --force-export to rebuild them. Numbers go to eval/results/latency_spike.json.

The texts are neutral filler built from the sentence banks below. No benchmark or
test-set text is used here.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = ROOT / "models" / "spike"
DEFAULT_RESULTS = ROOT / "eval" / "results" / "latency_spike.json"

CHUNK_TOKENS = 512  # PROJECT_SPEC §3.2: every chunk is 512 tokens, specials included
OVERLAP_TOKENS = 128  # ... and neighbouring chunks share 128 tokens
DOC_TOKENS = 2000
SEGMENTS_PER_LANGUAGE = 20
SEED = 20261209


@dataclass(frozen=True)
class Candidate:
    key: str
    model_id: str
    revision: str  # pinned so a re-run measures the same weights
    note: str


CANDIDATES: tuple[Candidate, ...] = (
    Candidate(
        key="qwen3-0.6b",
        model_id="Qwen/Qwen3-0.6B",
        revision="c1899de289a04d12100db370d81485cdf75e47ca",
        note="A: decoder with a classification head on the last token",
    ),
    Candidate(
        key="mdeberta-v3-base",
        model_id="microsoft/mdeberta-v3-base",
        revision="a0484667b22365f84929a935b5e50a51f71f159d",
        note="B: multilingual encoder",
    ),
)

EN_SENTENCES: tuple[str, ...] = (
    "The quarterly maintenance window is scheduled for the second weekend of the month.",
    "Please review the attached meeting notes before the planning session on Thursday.",
    "The build finished in eleven minutes after the cache was restored from the last run.",
    "Rainfall in the northern valleys was slightly above the seasonal average this spring.",
    "The library extends its opening hours during the examination period in June.",
    "A new bakery opened on the corner, and the queue reached the bus stop by nine.",
    "The function returns an empty list when the input directory contains no matching files.",
    "Visitors are asked to leave large bags at the cloakroom near the main entrance.",
    "The train to the coast departs from platform four every forty minutes on weekdays.",
    "Version 2.3 adds a progress bar and fixes a crash when the window is resized.",
    "The committee agreed to publish the minutes within five working days of each meeting.",
    "Soil samples were taken at three depths and stored in sealed containers until analysis.",
    "The recipe calls for two cups of flour, a pinch of salt and a spoonful of olive oil.",
    "Our support desk answers most questions within one business day.",
    "The museum's east wing reopened after a renovation that lasted almost two years.",
    "Each table in the report lists the sample size next to the measured rate.",
    "The hiking trail is closed after heavy snow, usually from December until early March.",
    "Remember to update the changelog whenever a public function changes its signature.",
    "The orchestra will perform three symphonies during its autumn tour of the region.",
    "Unit tests run offline and finish in under a minute on a typical laptop.",
    "The harbour ferry was delayed by fog, so the market opened later than usual.",
    "Students may borrow up to ten books at a time for a period of four weeks.",
    "The configuration file is read once at start-up and ignored afterwards.",
    "A gentle breeze carried the smell of pine across the lake in the early evening.",
)

ZH_SENTENCES: tuple[str, ...] = (
    "本季度的例行维护安排在每月第二个周末进行，届时部分服务会短暂中断。",
    "请在周四的规划会议之前阅读附件里的会议纪要，并准备好各自的进度说明。",
    "恢复上一次的缓存之后，整个构建过程只用了十一分钟就完成了。",
    "今年春天北部山谷的降雨量比往年同期的平均水平略高一些。",
    "图书馆在六月的考试周期间延长开放时间，晚上十点才闭馆。",
    "街角新开了一家面包店，早上九点排队的人已经排到了公交车站。",
    "当输入目录里没有符合条件的文件时，这个函数会返回一个空列表。",
    "请参观者把大件行李寄存在正门旁边的衣帽间，出馆时凭票领取。",
    "开往海边的列车在工作日每四十分钟一班，从四号站台发车。",
    "二点三版本新增了进度条，并修复了调整窗口大小时程序崩溃的问题。",
    "委员会同意在每次会议结束后的五个工作日内公布会议记录。",
    "土壤样本分别取自三个不同的深度，分析之前一直保存在密封容器里。",
    "这道菜需要两杯面粉、一小撮盐和一勺橄榄油，和面大约十分钟。",
    "客服团队通常会在一个工作日之内回复大部分用户的提问。",
    "博物馆的东翼经过将近两年的翻修，上个月重新对公众开放。",
    "报告里的每一张表格都在测得的比率旁边列出了样本数量。",
    "大雪过后登山步道会关闭，一般从十二月持续到第二年三月初。",
    "只要公开函数的签名发生变化，就要记得同步更新变更日志。",
    "乐团将在今年秋天的巡回演出中演奏三部交响曲，共计十二场。",
    "单元测试全部离线运行，在普通的笔记本电脑上不到一分钟就能跑完。",
    "港口的渡轮因为大雾晚点了，所以集市开门的时间比平时晚了一些。",
    "学生每次最多可以借阅十本书，借期为四个星期，可以续借一次。",
    "配置文件只在程序启动时读取一次，之后的修改要重启才会生效。",
    "傍晚时分，微风把松树的气味从湖的对岸吹了过来，天色渐渐暗下去。",
)

SENTENCES: dict[str, tuple[str, ...]] = {"en": EN_SENTENCES, "zh": ZH_SENTENCES}


@dataclass(frozen=True)
class Stats:
    runs: int
    p50_ms: float
    p95_ms: float
    mean_ms: float
    min_ms: float
    max_ms: float


@dataclass
class PrecisionResult:
    precision: str  # "fp32" | "int8"
    file_mb: float
    load_s: float
    chunk: dict[str, Stats] = field(default_factory=dict)  # by language
    document: dict[str, Stats] = field(default_factory=dict)  # by language
    document_chunk_lengths: dict[str, list[int]] = field(default_factory=dict)


def summarize(samples_ms: list[float]) -> Stats:
    if not samples_ms:
        raise ValueError("no timing samples")
    return Stats(
        runs=len(samples_ms),
        p50_ms=round(float(np.percentile(samples_ms, 50)), 2),
        p95_ms=round(float(np.percentile(samples_ms, 95)), 2),
        mean_ms=round(statistics.fmean(samples_ms), 2),
        min_ms=round(min(samples_ms), 2),
        max_ms=round(max(samples_ms), 2),
    )


# --- machine ---------------------------------------------------------------


def cpu_model() -> str:
    if sys.platform == "win32":
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        )
        with key:
            value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
        return str(value).strip()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown"


def physical_cores() -> int | None:
    """Best effort. ONNX Runtime's default thread count is the physical core count."""
    try:
        if sys.platform == "win32":
            out = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-CimInstance Win32_Processor | Measure-Object NumberOfCores -Sum).Sum",
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            ).stdout
            return int(out.strip())
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.exists():
            cores: set[tuple[str, str]] = set()
            physical, core = "0", "0"
            for line in cpuinfo.read_text(encoding="utf-8").splitlines():
                if line.startswith("physical id"):
                    physical = line.split(":", 1)[1].strip()
                elif line.startswith("core id"):
                    core = line.split(":", 1)[1].strip()
                    cores.add((physical, core))
            return len(cores) or None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def machine_info() -> dict[str, object]:
    return {
        "cpu": cpu_model(),
        "logical_cores": os.cpu_count(),
        "physical_cores": physical_cores(),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "packages": {
            name: metadata.version(name)
            for name in ("torch", "transformers", "tokenizers", "onnx", "onnxruntime", "numpy")
        },
    }


# --- inputs ----------------------------------------------------------------


def special_affixes(tokenizer: Any) -> tuple[list[int], list[int]]:
    """The ids the tokenizer puts before and after a single sequence."""
    probe = "latency"
    bare: list[int] = list(tokenizer(probe, add_special_tokens=False)["input_ids"])
    full: list[int] = list(tokenizer(probe, add_special_tokens=True)["input_ids"])
    for start in range(len(full) - len(bare) + 1):
        if full[start : start + len(bare)] == bare:
            return full[:start], full[start + len(bare) :]
    raise RuntimeError("could not locate the special tokens around a single sequence")


def content_ids(tokenizer: Any, language: str, wanted: int, rng: random.Random) -> list[int]:
    """Exactly `wanted` content token ids of shuffled filler text in one language."""
    bank = SENTENCES[language]
    joiner = "" if language == "zh" else " "
    text = ""
    ids: list[int] = []
    while len(ids) < wanted:
        text += joiner.join(rng.sample(bank, k=len(bank))) + ("\n" if language == "zh" else "\n\n")
        ids = list(tokenizer(text, add_special_tokens=False)["input_ids"])
    return ids[:wanted]


def to_feed(ids: list[int]) -> dict[str, Any]:
    arr = np.asarray([ids], dtype=np.int64)
    return {"input_ids": arr, "attention_mask": np.ones_like(arr)}


def chunk_inputs(tokenizer: Any, language: str, rng: random.Random) -> list[dict[str, Any]]:
    prefix, suffix = special_affixes(tokenizer)
    room = CHUNK_TOKENS - len(prefix) - len(suffix)
    feeds = []
    for _ in range(SEGMENTS_PER_LANGUAGE):
        ids = prefix + content_ids(tokenizer, language, room, rng) + suffix
        if len(ids) != CHUNK_TOKENS:
            raise RuntimeError(f"expected {CHUNK_TOKENS} tokens, built {len(ids)}")
        feeds.append(to_feed(ids))
    return feeds


def document_windows(n_content: int, room: int, overlap: int) -> list[tuple[int, int]]:
    """Content-token windows of at most `room` tokens, neighbours sharing `overlap`.

    A stand-in for src/ipiguard/chunking.py, which does not exist yet (P1). It
    only has to produce the same number and sizes of chunks.
    """
    if not 0 <= overlap < room:
        raise ValueError("overlap must be smaller than the chunk")
    windows = []
    start = 0
    while True:
        end = min(start + room, n_content)
        windows.append((start, end))
        if end == n_content:
            return windows
        start += room - overlap


def document_inputs(tokenizer: Any, language: str, rng: random.Random) -> list[dict[str, Any]]:
    prefix, suffix = special_affixes(tokenizer)
    room = CHUNK_TOKENS - len(prefix) - len(suffix)
    ids = content_ids(tokenizer, language, DOC_TOKENS, rng)
    return [
        to_feed(prefix + ids[start:end] + suffix)
        for start, end in document_windows(len(ids), room, OVERLAP_TOKENS)
    ]


# --- export ----------------------------------------------------------------


def _onnx_file_mb(path: Path) -> float:
    """Size of an ONNX model including external-data files written next to it."""
    total = sum(p.stat().st_size for p in path.parent.glob(path.name + "*"))
    return round(total / 1e6, 1)


def _export_fp32(candidate: Candidate, out_dir: Path, fp32_path: Path) -> dict[str, Any]:
    """The PyTorch half: load, export fp32 ONNX, compare ONNX with PyTorch.

    Runs in its own process (see export_candidate), so everything it holds is
    released before quantization starts.
    """
    import onnxruntime as ort
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(candidate.model_id, revision=candidate.revision)
    model = AutoModelForSequenceClassification.from_pretrained(
        candidate.model_id, revision=candidate.revision, num_labels=2, dtype=torch.float32
    )
    if model.config.pad_token_id is None:
        # Qwen's classification head pools the last non-pad token (CLAUDE.md).
        pad = tokenizer.pad_token_id
        if pad is None:
            pad = tokenizer.eos_token_id
        if pad is None:
            raise RuntimeError(f"{candidate.model_id}: no pad or eos token for pad_token_id")
        model.config.pad_token_id = pad
    model.eval()
    takes_cache = "use_cache" in model.forward.__code__.co_varnames

    class Wrapper(torch.nn.Module):  # type: ignore[misc]
        def __init__(self, inner: Any) -> None:
            super().__init__()
            self.inner = inner

        def forward(self, input_ids: Any, attention_mask: Any) -> Any:
            extra = {"use_cache": False} if takes_cache else {}
            return self.inner(input_ids=input_ids, attention_mask=attention_mask, **extra).logits

    wrapper = Wrapper(model).eval()
    rng = random.Random(SEED)
    prefix, suffix = special_affixes(tokenizer)
    room = CHUNK_TOKENS - len(prefix) - len(suffix)
    example = prefix + content_ids(tokenizer, "en", room, rng) + suffix
    short = prefix + content_ids(tokenizer, "zh", 150, rng) + suffix
    ex_ids = torch.tensor([example], dtype=torch.long)
    ex_mask = torch.ones_like(ex_ids)

    exporter = "dynamo"
    with torch.no_grad():
        try:
            batch, seq = torch.export.Dim("batch"), torch.export.Dim("sequence")
            program = torch.onnx.export(
                wrapper,
                (ex_ids, ex_mask),
                input_names=["input_ids", "attention_mask"],
                output_names=["logits"],
                dynamic_shapes={
                    "input_ids": {0: batch, 1: seq},
                    "attention_mask": {0: batch, 1: seq},
                },
                dynamo=True,
            )
            program.save(str(fp32_path), external_data=True)
        except Exception as exc:  # the dynamo exporter does not cover every model
            print(f"  dynamo export failed ({type(exc).__name__}: {exc}); trying torchscript")
            exporter = "torchscript"
            torch.onnx.export(
                wrapper,
                (ex_ids, ex_mask),
                str(fp32_path),
                input_names=["input_ids", "attention_mask"],
                output_names=["logits"],
                dynamic_axes={
                    "input_ids": {0: "batch", 1: "sequence"},
                    "attention_mask": {0: "batch", 1: "sequence"},
                },
                opset_version=17,
                dynamo=False,
            )

    # Check before quantizing (CLAUDE.md): same inputs through PyTorch and ONNX.
    session = ort.InferenceSession(str(fp32_path), providers=["CPUExecutionProvider"])
    max_abs_err = 0.0
    with torch.no_grad():
        for ids in (example, short):
            torch_logits = wrapper(
                torch.tensor([ids], dtype=torch.long), torch.ones((1, len(ids)), dtype=torch.long)
            ).numpy()
            onnx_logits = session.run(["logits"], to_feed(ids))[0]
            max_abs_err = max(max_abs_err, float(np.abs(torch_logits - onnx_logits).max()))
    del session

    tokenizer.save_pretrained(str(out_dir / "tokenizer"))
    return {
        "parameters_m": round(sum(p.numel() for p in model.parameters()) / 1e6, 1),
        "exporter": exporter,
        "onnx_vs_pytorch_max_abs_err": max_abs_err,
        "example_ids": example,
    }


_QUANTIZE = (
    "import sys;"
    "from onnxruntime.quantization import QuantType, quantize_dynamic;"
    "quantize_dynamic(sys.argv[1], sys.argv[2], weight_type=QuantType.QInt8)"
)


def export_candidate(candidate: Candidate, out_dir: Path) -> dict[str, object]:
    """Export fp32 ONNX, check it against PyTorch, write an int8 copy."""
    import onnx
    import onnxruntime as ort

    out_dir.mkdir(parents=True, exist_ok=True)
    fp32_dir, int8_dir = out_dir / "fp32", out_dir / "int8"
    fp32_dir.mkdir(exist_ok=True)
    int8_dir.mkdir(exist_ok=True)
    fp32_path, int8_path = fp32_dir / "model.onnx", int8_dir / "model.onnx"

    # Each heavy step runs in a fresh process. Qwen's fp32 weights are 2.4 GB, and
    # on a 16 GB machine ONNX Runtime's quantizer (which copies the whole model)
    # hit MemoryError while PyTorch's memory was still held by a parent process.
    stage = [sys.executable, str(Path(__file__).resolve()), "--out-dir", str(out_dir.parent)]
    subprocess.run([*stage, "--stage-export-fp32", candidate.key], check=True)
    exported: dict[str, Any] = json.loads(
        (out_dir / "export_fp32.json").read_text(encoding="utf-8")
    )
    example: list[int] = exported.pop("example_ids")

    # int8 weights are a quarter of fp32, so the result fits in one file for both.
    subprocess.run([sys.executable, "-c", _QUANTIZE, str(fp32_path), str(int8_path)], check=True)

    # Evidence that quantization took effect: integer MatMuls replace float ones.
    counted = {"MatMulInteger", "DynamicQuantizeLinear", "MatMul", "Gemm"}
    quantized_ops: dict[str, int] = {}
    for node in onnx.load(str(int8_path), load_external_data=False).graph.node:
        if node.op_type in counted:
            quantized_ops[node.op_type] = quantized_ops.get(node.op_type, 0) + 1

    def logits(path: Path) -> Any:
        session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
        return session.run(["logits"], to_feed(example))[0]

    int8_shift = float(np.abs(logits(fp32_path) - logits(int8_path)).max())

    meta: dict[str, object] = {
        "model_id": candidate.model_id,
        "revision": candidate.revision,
        **exported,
        "int8_vs_fp32_max_abs_logit_shift": int8_shift,
        "int8_op_counts": quantized_ops,
        "exported_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (out_dir / "export_meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return meta


# --- timing ----------------------------------------------------------------


def time_runs(session: Any, feeds: list[dict[str, Any]], runs: int) -> list[float]:
    """`runs` single-input calls, cycling through the inputs. Milliseconds."""
    samples = []
    for i in range(runs):
        feed = feeds[i % len(feeds)]
        start = time.perf_counter()
        session.run(["logits"], feed)
        samples.append((time.perf_counter() - start) * 1000.0)
    return samples


def time_document(session: Any, chunks: list[dict[str, Any]], runs: int) -> list[float]:
    """Total over a document's chunks, one chunk per call, `runs` times."""
    totals = []
    for _ in range(runs):
        start = time.perf_counter()
        for feed in chunks:
            session.run(["logits"], feed)
        totals.append((time.perf_counter() - start) * 1000.0)
    return totals


def measure(
    model_path: Path,
    precision: str,
    tokenizer: Any,
    *,
    threads: int,
    runs: int,
    warmup: int,
    doc_runs: int,
) -> PrecisionResult:
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    if threads > 0:
        options.intra_op_num_threads = threads
    start = time.perf_counter()
    session = ort.InferenceSession(str(model_path), options, providers=["CPUExecutionProvider"])
    load_s = round(time.perf_counter() - start, 2)

    result = PrecisionResult(
        precision=precision, file_mb=_onnx_file_mb(model_path), load_s=load_s
    )
    rng = random.Random(SEED)
    for language in ("zh", "en"):
        feeds = chunk_inputs(tokenizer, language, rng)
        time_runs(session, feeds, warmup)
        result.chunk[language] = summarize(time_runs(session, feeds, runs))

        chunks = document_inputs(tokenizer, language, rng)
        time_document(session, chunks, 1)
        result.document[language] = summarize(time_document(session, chunks, doc_runs))
        result.document_chunk_lengths[language] = [
            int(feed["input_ids"].shape[1]) for feed in chunks
        ]
    return result


# --- main ------------------------------------------------------------------


def render(results: dict[str, Any]) -> str:
    lines = [
        f"CPU: {results['machine']['cpu']} "
        f"({results['machine']['physical_cores']} physical / "
        f"{results['machine']['logical_cores']} logical cores)",
        "",
    ]
    for run in results["runs"]:
        threads = run["threads"] or "ONNX Runtime default"
        lines += [
            f"intra-op threads: {threads}",
            "",
            "| model | precision | size MB | chunk zh p50 / p95 ms | chunk en p50 / p95 ms "
            "| doc zh p50 / p95 ms | doc en p50 / p95 ms |",
            "|---|---|--:|--:|--:|--:|--:|",
        ]
        for key, model in run["models"].items():
            for prec in model["precisions"]:
                c, d = prec["chunk"], prec["document"]
                lines.append(
                    f"| {key} | {prec['precision']} | {prec['file_mb']:.0f} "
                    f"| {c['zh']['p50_ms']:.0f} / {c['zh']['p95_ms']:.0f} "
                    f"| {c['en']['p50_ms']:.0f} / {c['en']['p95_ms']:.0f} "
                    f"| {d['zh']['p50_ms']:.0f} / {d['zh']['p95_ms']:.0f} "
                    f"| {d['en']['p50_ms']:.0f} / {d['en']['p95_ms']:.0f} |"
                )
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--model", action="append", choices=[c.key for c in CANDIDATES], help="default: both"
    )
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument(
        "--threads",
        type=int,
        nargs="+",
        default=[0],
        help="ONNX Runtime intra-op threads; 0 = its default (physical cores). Several = a sweep",
    )
    parser.add_argument("--runs", type=int, default=50, help="timed runs per language")
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--doc-runs", type=int, default=10)
    parser.add_argument("--force-export", action="store_true")
    parser.add_argument("--stage-export-fp32", metavar="KEY", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.stage_export_fp32:  # internal: one export step in its own process
        candidate = next(c for c in CANDIDATES if c.key == args.stage_export_fp32)
        model_dir = args.out_dir / candidate.key
        exported = _export_fp32(candidate, model_dir, model_dir / "fp32" / "model.onnx")
        (model_dir / "export_fp32.json").write_text(json.dumps(exported), encoding="utf-8")
        return

    from transformers import AutoTokenizer

    wanted = [c for c in CANDIDATES if not args.model or c.key in args.model]
    results: dict[str, Any] = {
        "measured_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": machine_info(),
        "settings": {
            "chunk_tokens": CHUNK_TOKENS,
            "overlap_tokens": OVERLAP_TOKENS,
            "document_tokens": DOC_TOKENS,
            "segments_per_language": SEGMENTS_PER_LANGUAGE,
            "runs_per_language": args.runs,
            "warmup_runs": args.warmup,
            "document_runs": args.doc_runs,
            "batch_size": 1,
            "provider": "CPUExecutionProvider",
            "timed": "session.run only; tokenization is not included",
        },
        "runs": [],
    }

    exports: dict[str, dict[str, object]] = {}
    for candidate in wanted:
        model_dir = args.out_dir / candidate.key
        meta_path = model_dir / "export_meta.json"
        if args.force_export or not meta_path.exists():
            print(f"exporting {candidate.model_id} ...")
            exports[candidate.key] = export_candidate(candidate, model_dir)
        else:
            exports[candidate.key] = json.loads(meta_path.read_text(encoding="utf-8"))
            print(f"reusing the export in {model_dir}")

    for threads in args.threads:
        run: dict[str, Any] = {"threads": threads, "models": {}}
        for candidate in wanted:
            model_dir = args.out_dir / candidate.key
            tokenizer = AutoTokenizer.from_pretrained(str(model_dir / "tokenizer"))
            precisions = []
            for precision in ("fp32", "int8"):
                print(f"timing {candidate.key} {precision}, threads={threads or 'default'} ...")
                measured = measure(
                    model_dir / precision / "model.onnx",
                    precision,
                    tokenizer,
                    threads=threads,
                    runs=args.runs,
                    warmup=args.warmup,
                    doc_runs=args.doc_runs,
                )
                precisions.append(asdict(measured))
            run["models"][candidate.key] = {
                "note": candidate.note,
                "export": exports[candidate.key],
                "precisions": precisions,
            }
        results["runs"].append(run)

    args.results.parent.mkdir(parents=True, exist_ok=True)
    args.results.write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print()
    print(render(results))
    print(f"wrote {args.results}")


if __name__ == "__main__":
    main()
