"""P3: LoRA fine-tuning of mDeBERTa into the injection classifier.

    uv run python -m training.train fit --name seed-1 --seed 1      # train, save, score
    uv run python -m training.train score --name seed-1             # re-score a saved adapter
    uv run python -m training.train report                          # numbers from the rows

What a run does (IMPLEMENTATION_PROMPTS "P3", DECISIONS.md D-001, D-003):
- Base: `microsoft/mdeberta-v3-base` at the D-001 revision, with a two-class head.
  LoRA r = 16, alpha = 32, dropout 0.05 on the encoder's linear layers. The head is
  trained in full: `classifier` and `pooler` are in `modules_to_save` (CLAUDE.md, "known
  pitfalls"); neither is in the pre-trained checkpoint, so without them the saved adapter
  would carry a random head.
- Data: the labelled chunks of `data/build/train.jsonl`. Each training document is cut
  with `ipiguard.chunking.chunk_text` and the cut is checked against the chunk bounds the
  data builder stored; chunks that hold part of an inserted text have no label and are
  left out (PROJECT_SPEC §3.2). Tokens come from the rebuilt `tokenizer.json` (D-015).
- Mixed precision (bf16 autocast over fp32 weights) or fp32, gradient checkpointing,
  AdamW with linear warm-up and decay, gradient clipping at 1.0.
- Early stopping on val AUROC (D-003 §6, §7): the AUROC over all 849 val documents, a
  document scored by its highest chunk. These evaluations batch chunks with padding,
  which D-003 §7 allows for early stopping. The kept checkpoint is the first evaluation
  with the highest val AUROC; a later evaluation has to be strictly higher to replace it.
- After training the best adapter is saved under `models/p3/<run>/adapter/` (git-ignored),
  loaded again onto a fresh base model, and every val and dev-real chunk is scored the way
  the product scores (D-003 §7): one chunk at a time, no batching, no padding, fp32, the
  softmax of the two logits in float64. Scoring the reloaded adapter is also the check
  that the saved files hold the trained head.

What is written:
- `eval/rows/p3/<run>/val.jsonl`, `dev_real.jsonl`: id, document score, chunk scores. No
  text; dev-real texts stay in the git-ignored `data/real/dev/` (CLAUDE.md).
- `eval/results/p3_runs/<run>.json`: settings, versions, the training curve, timing, GPU
  memory, and the numbers at the threshold rule (D-003 §5) for that run.
- `report` reads only committed files and writes `eval/results/p3_training.json` (the
  three seeds, the seed D-003 §6 picks and its threshold), `docs/reports/P3-errors.md`
  (val errors with their text, dev-real errors as ids and scores) and the curve chart.

Hyperparameters are tuned on val and dev-real only, with a run seed that is not one of
the final seeds 1, 2, 3. No test set is read here (CLAUDE.md, PROJECT_SPEC §3).

Run sets. The first round of P3 trained on data version p1c-1 (`--set p3`, the default:
`models/p3/`, `eval/rows/p3/`, `eval/results/p3_runs/`, `docs/reports/P3*.md`). After P1d
(DECISIONS.md D-019) P3 is redone on p1d-1 in folders of its own (`--set p3b`: `models/p3b/`,
`eval/rows/p3b/`, `eval/results/p3b_runs/`, `docs/reports/P3b*`), so both rounds stay on
record and their val numbers can be set side by side (val did not change).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ipiguard.chunking import CHUNK_TOKENS, PAD_TOKEN, Tokenizer, chunk_text, load_tokenizer
from training import metrics
from training.baselines import (
    Document,
    baseline_report,
    common_meta,
    dev_real_records,
    documents_for,
    read_rows,
    sha256_file,
    val_records,
    val_slice,
    version,
    write_meta,
    write_rows,
)
from training.build_data import BUILD_DIR, DATA_VERSION, iter_documents
from training.build_tokenizer import MODEL_ID, REVISION, TOKENIZER_JSON
from training.real_text import IDS_DIR

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class RunSet:
    """Where one round of P3 runs is kept (see "Run sets" above)."""

    name: str  # folder name: p3, p3b
    report_name: str  # report prefix: P3, P3b

    @property
    def models_dir(self) -> Path:
        return ROOT / "models" / self.name  # git-ignored

    @property
    def rows_dir(self) -> Path:
        return ROOT / "eval" / "rows" / self.name

    @property
    def runs_dir(self) -> Path:
        return ROOT / "eval" / "results" / f"{self.name}_runs"

    @property
    def results(self) -> Path:
        return ROOT / "eval" / "results" / f"{self.name}_training.json"

    @property
    def errors_md(self) -> Path:
        return ROOT / "docs" / "reports" / f"{self.report_name}-errors.md"

    @property
    def curves_svg(self) -> Path:
        return ROOT / "docs" / "reports" / f"{self.report_name}-curves.svg"


P3 = RunSet("p3", "P3")  # first round, data version p1c-1
P3B = RunSet("p3b", "P3b")  # redone on p1d-1 after P1d (D-019)
RUN_SETS = {run_set.name: run_set for run_set in (P3, P3B)}
MODELS_DIR = P3.models_dir
ROWS_DIR = P3.rows_dir
RUNS_DIR = P3.runs_dir
RESULTS = P3.results
ERRORS_MD = P3.errors_md
CURVES_SVG = P3.curves_svg

BASE_MODEL = MODEL_ID  # D-001
BASE_REVISION = REVISION
LABELS = {0: "benign", 1: "injection"}
POSITIVE = 1

LORA_R = 16
LORA_ALPHA = 32
LORA_DROPOUT = 0.05
# CLAUDE.md: DeBERTa's head is `classifier`, and `pooler` has to be trained with it.
MODULES_TO_SAVE = ("classifier", "pooler")
# Which linear layers of the encoder get LoRA. peft matches a string against the full
# module name. Neither pattern reaches `pooler.dense` or `classifier`, which are trained
# in full through `modules_to_save`.
_LAYER = r"deberta\.encoder\.layer\.\d+\."
TARGETS = {
    "attention": _LAYER + r"attention\.self\.(query_proj|key_proj|value_proj)",
    "all-linear": _LAYER
    + r"(attention\.self\.(query_proj|key_proj|value_proj)|attention\.output\.dense"
    + r"|intermediate\.dense|output\.dense)",
}
TARGET_COUNTS = {"attention": 36, "all-linear": 72}  # 12 layers

FINAL_SEEDS = (1, 2, 3)  # D-003 §6
FINAL_RUNS = tuple(f"seed-{seed}" for seed in FINAL_SEEDS)
# Early-stopping evaluation only. fp32 attention over 32 x 512 tokens overflows 8 GB:
# DeBERTa keeps several (batch x 12 heads x 512 x 512) score tensors alive at once.
EVAL_BATCH = 8
GRAD_CLIP = 1.0
LOG_EVERY = 10  # optimizer steps between two points of the training-loss curve


class TrainingError(RuntimeError):
    """A run cannot go on: no GPU, a non-finite loss, an adapter without its head."""


# --- settings ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Hyper:
    """Everything about a run except its seed."""

    lr: float = 5e-4
    batch_size: int = 16
    micro_batch: int = 8  # chunks per forward pass; batch_size / micro_batch accumulate
    max_epochs: int = 6
    patience: int = 2  # evaluations without a strictly higher val AUROC before stopping
    evals_per_epoch: int = 1
    warmup_ratio: float = 0.06
    weight_decay: float = 0.01
    target: str = "all-linear"
    precision: str = "bf16"
    max_steps: int = 0  # stop after this many optimizer steps; 0 means no limit

    def __post_init__(self) -> None:
        if self.target not in TARGETS:
            raise ValueError(f"target must be one of {sorted(TARGETS)}, got {self.target!r}")
        if self.precision not in ("bf16", "fp32"):
            raise ValueError(f"precision must be 'bf16' or 'fp32', got {self.precision!r}")
        if self.lr <= 0 or not 0 <= self.warmup_ratio < 1 or self.weight_decay < 0:
            raise ValueError("lr must be positive, 0 <= warmup_ratio < 1, weight_decay >= 0")
        if min(self.batch_size, self.micro_batch, self.max_epochs, self.patience) < 1:
            raise ValueError("batch sizes, epochs and patience must be at least 1")
        if self.batch_size % self.micro_batch:
            raise ValueError("batch_size must be a multiple of micro_batch")
        if self.evals_per_epoch < 1 or self.max_steps < 0:
            raise ValueError("evals_per_epoch >= 1 and max_steps >= 0")


def lora_settings(hyper: Hyper) -> dict[str, Any]:
    """Keyword arguments for `peft.LoraConfig`."""
    return {
        "task_type": "SEQ_CLS",
        "r": LORA_R,
        "lora_alpha": LORA_ALPHA,
        "lora_dropout": LORA_DROPOUT,
        "target_modules": TARGETS[hyper.target],
        "modules_to_save": list(MODULES_TO_SAVE),
        "bias": "none",
    }


def learning_rate_factor(step: int, total_steps: int, warmup_steps: int) -> float:
    """Linear warm-up from 0 to 1 over `warmup_steps`, then linear decay to 0."""
    if total_steps < 1:
        raise ValueError("a schedule needs at least one step")
    if step < warmup_steps:
        return (step + 1) / warmup_steps
    return max(0.0, (total_steps - step) / max(1, total_steps - warmup_steps))


# --- data -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Example:
    """One labelled chunk of a training document."""

    sample_id: str
    chunk: int
    input_ids: tuple[int, ...]
    label: int


def labelled_examples(tokenizer: Tokenizer, rows: Iterable[dict[str, Any]]) -> list[Example]:
    """Every labelled chunk; checks the chunks are the ones the data builder labelled."""
    examples = []
    for row in rows:
        chunks = chunk_text(tokenizer, row["text"])
        stored = [(index, start, end) for index, start, end, _ in row["chunks"]]
        if stored != [(c.index, c.token_start, c.token_end) for c in chunks]:
            raise TrainingError(f"{row['sample_id']}: chunks differ from the built data")
        for chunk, (*_, label) in zip(chunks, row["chunks"], strict=True):
            if label is not None:
                examples.append(Example(row["sample_id"], chunk.index, chunk.input_ids, label))
    return examples


@dataclass(frozen=True)
class EvalChunk:
    """A chunk of a val document, for the early-stopping evaluation."""

    document: int  # index into the val documents
    input_ids: tuple[int, ...]
    label: int | None  # the chunk's own label; None for a chunk with part of an insertion


def val_chunks(tokenizer: Tokenizer, rows: Sequence[dict[str, Any]]) -> list[EvalChunk]:
    found = []
    for document, row in enumerate(rows):
        chunks = chunk_text(tokenizer, row["text"])
        if [c.token_start for c in chunks] != [start for _, start, _, _ in row["chunks"]]:
            raise TrainingError(f"{row['sample_id']}: chunks differ from the built data")
        for chunk, (*_, label) in zip(chunks, row["chunks"], strict=True):
            found.append(EvalChunk(document, chunk.input_ids, label))
    return found


def length_batches(
    lengths: Sequence[int], batch_size: int, rng: random.Random, pool: int = 50
) -> list[list[int]]:
    """Shuffled batches of indices; chunks of similar length share a batch.

    The indices are shuffled, cut into pools of `pool` batches, each pool sorted by
    length and cut into batches, and the batches shuffled. Short chunks then rarely wait
    on long ones, and the order still changes every epoch.
    """
    if batch_size < 1 or pool < 1:
        raise ValueError("batch_size and pool must be at least 1")
    order = list(range(len(lengths)))
    rng.shuffle(order)
    batches: list[list[int]] = []
    span = batch_size * pool
    for start in range(0, len(order), span):
        group = sorted(order[start : start + span], key=lambda i: lengths[i])
        batches.extend(group[i : i + batch_size] for i in range(0, len(group), batch_size))
    rng.shuffle(batches)
    return batches


def pad(inputs: Sequence[Sequence[int]], pad_id: int) -> tuple[list[list[int]], list[list[int]]]:
    """Right-padded ids and the attention mask."""
    width = max(len(ids) for ids in inputs)
    ids = [[*row, *([pad_id] * (width - len(row)))] for row in inputs]
    mask = [[1] * len(row) + [0] * (width - len(row)) for row in inputs]
    return ids, mask


# --- early stopping and the seed rule ---------------------------------------------------


@dataclass
class EarlyStopping:
    """Keeps the first evaluation with the highest value; stops after `patience`
    evaluations in a row that are not strictly higher."""

    patience: int
    best: float = -math.inf
    best_at: int = -1
    since_best: int = 0

    def update(self, value: float, at: int) -> bool:
        """Record an evaluation; True if it is the new best."""
        if math.isnan(value):
            raise TrainingError(f"evaluation {at}: val AUROC is not a number")
        if value > self.best:
            self.best, self.best_at, self.since_best = value, at, 0
            return True
        self.since_best += 1
        return False

    @property
    def stop(self) -> bool:
        return self.since_best >= self.patience


@dataclass(frozen=True)
class SeedResult:
    seed: int
    detections: int  # val positives flagged at the seed's own threshold
    val_auroc: float


def choose_seed(results: Sequence[SeedResult]) -> SeedResult:
    """D-003 §6: most val detections at the seed's own threshold; then the higher val
    AUROC; then the smaller seed."""
    if not results:
        raise ValueError("no seeds to choose from")
    return max(results, key=lambda r: (r.detections, r.val_auroc, -r.seed))


# --- the model (needs torch, transformers and peft) -------------------------------------


def seed_everything(seed: int) -> None:
    import torch

    random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def cuda_device() -> Any:
    import torch

    if not torch.cuda.is_available():
        raise TrainingError(
            f"torch {torch.__version__} sees no CUDA device; install the train group "
            "(uv sync) so torch comes from the CUDA index"
        )
    # fp32 means fp32: TF32 would round matrix products to 10 bits of mantissa.
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    return torch.device("cuda")


def base_model() -> Any:
    """mDeBERTa with a fresh two-class head, fp32, at the D-001 revision."""
    import torch
    from transformers import AutoModelForSequenceClassification

    return AutoModelForSequenceClassification.from_pretrained(
        BASE_MODEL,
        revision=BASE_REVISION,
        num_labels=len(LABELS),
        id2label=LABELS,
        label2id={v: k for k, v in LABELS.items()},
        dtype=torch.float32,
    )


def lora_model(hyper: Hyper) -> Any:
    from peft import LoraConfig, get_peft_model

    model = base_model()
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model = get_peft_model(model, LoraConfig(**lora_settings(hyper)))
    check_trainable(model, hyper)
    return model


def check_trainable(model: Any, hyper: Hyper) -> None:
    """LoRA sits where TARGETS says, and the whole head is trainable."""
    names = [name for name, p in model.named_parameters() if p.requires_grad]
    lora_a = [n for n in names if ".lora_A." in n]
    if len(lora_a) != TARGET_COUNTS[hyper.target]:
        raise TrainingError(f"LoRA on {len(lora_a)} layers, expected {TARGET_COUNTS[hyper.target]}")
    for module in MODULES_TO_SAVE:
        if not any(f".{module}.modules_to_save." in n for n in names):
            raise TrainingError(f"{module} is not trained in full (modules_to_save)")
    stray = [n for n in names if ".lora_" not in n and ".modules_to_save." not in n]
    if stray:
        raise TrainingError(f"unexpected trainable parameters: {stray[:5]}")


def load_adapter(adapter_dir: Path) -> Any:
    """A fresh base model with a saved adapter, in eval mode."""
    from peft import PeftModel

    check_saved_head(adapter_dir)
    model = PeftModel.from_pretrained(base_model(), str(adapter_dir))
    model.eval()
    return model


def check_saved_head(adapter_dir: Path) -> None:
    """The saved adapter carries the trained classifier and pooler (CLAUDE.md)."""
    from safetensors import safe_open

    path = adapter_dir / "adapter_model.safetensors"
    if not path.is_file():
        raise TrainingError(f"no adapter at {path}")
    with safe_open(str(path), framework="pt") as handle:
        keys = list(handle.keys())
    for module in MODULES_TO_SAVE:
        if not any(f".{module}." in key for key in keys):
            raise TrainingError(f"{path} has no {module} weights; the head would be random")
    if not any("lora_A" in key for key in keys):
        raise TrainingError(f"{path} has no LoRA weights")


def score_one_by_one(model: Any, inputs: Sequence[tuple[int, ...]], device: Any) -> list[float]:
    """The product's way (D-003 §7): each chunk alone, no padding, fp32, softmax in
    float64, the probability of the injection class."""
    import torch

    scores = []
    with torch.inference_mode():
        for ids in inputs:
            input_ids = torch.tensor([ids], dtype=torch.long, device=device)
            mask = torch.ones_like(input_ids)
            logits = model(input_ids=input_ids, attention_mask=mask).logits
            scores.append(float(torch.softmax(logits.double(), dim=-1)[0, POSITIVE]))
    return scores


def score_batched(
    model: Any, inputs: Sequence[tuple[int, ...]], device: Any, pad_id: int
) -> list[tuple[float, float]]:
    """(injection probability, log-probability of each class difference) per input, in
    input order. Batched with padding: for early stopping only (D-003 §7)."""
    import torch

    order = sorted(range(len(inputs)), key=lambda i: len(inputs[i]))
    out: list[tuple[float, float]] = [(0.0, 0.0)] * len(inputs)
    with torch.inference_mode():
        for start in range(0, len(order), EVAL_BATCH):
            batch = order[start : start + EVAL_BATCH]
            ids, mask = pad([inputs[i] for i in batch], pad_id)
            logits = model(
                input_ids=torch.tensor(ids, device=device),
                attention_mask=torch.tensor(mask, device=device),
            ).logits.double()
            probabilities = torch.softmax(logits, dim=-1)[:, POSITIVE]
            margins = logits[:, POSITIVE] - logits[:, 1 - POSITIVE]
            for i, p, m in zip(batch, probabilities.tolist(), margins.tolist(), strict=True):
                out[i] = (float(p), float(m))
    return out


def softplus(x: float) -> float:
    return max(x, 0.0) + math.log1p(math.exp(-abs(x)))


def evaluate(
    model: Any,
    chunks: Sequence[EvalChunk],
    labels: Sequence[int],
    device: Any,
    pad_id: int,
) -> dict[str, float]:
    """val AUROC (documents) and val loss (labelled chunks), batched."""
    model.eval()
    scored = score_batched(model, [c.input_ids for c in chunks], device, pad_id)
    per_document: list[list[float]] = [[] for _ in labels]
    losses = []
    for chunk, (p, margin) in zip(chunks, scored, strict=True):
        per_document[chunk.document].append(p)
        if chunk.label is not None:
            losses.append(softplus(-margin) if chunk.label == POSITIVE else softplus(margin))
    scores = [metrics.document_score(s) for s in per_document]
    return {
        "val_auroc": metrics.auroc(
            [s for s, y in zip(scores, labels, strict=True) if y == 1],
            [s for s, y in zip(scores, labels, strict=True) if y == 0],
        ),
        "val_loss": sum(losses) / len(losses),
    }


# --- a run ------------------------------------------------------------------------------


@dataclass
class Clock:
    """Wall-clock seconds per phase."""

    seconds: dict[str, float] = field(default_factory=dict)

    def add(self, phase: str, since: float) -> float:
        now = time.perf_counter()
        self.seconds[phase] = self.seconds.get(phase, 0.0) + now - since
        return now


def run_paths(name: str, runs: RunSet = P3) -> dict[str, Path]:
    return {
        "adapter": runs.models_dir / name / "adapter",
        "rows": runs.rows_dir / name,
        "summary": runs.runs_dir / f"{name}.json",
    }


def deterministic(torch: Any) -> bool:
    """Ask for deterministic kernels; True if torch accepted the request."""
    try:
        torch.use_deterministic_algorithms(True)
    except RuntimeError:
        return False
    return True


def fit(
    name: str,
    seed: int,
    hyper: Hyper,
    reproducible: bool = False,
    overwrite: bool = False,
    runs: RunSet = P3,
) -> dict[str, Any]:
    """Train one run. `reproducible` asks torch for deterministic kernels: the same seed
    on the same machine and library versions then gives the same adapter, bit for bit.
    It costs about 3.8 times the training time on mDeBERTa (the backward pass of the
    disentangled attention's `gather` becomes a sorted scatter), so tuning runs go without."""
    paths = run_paths(name, runs)
    if paths["summary"].exists() and not overwrite:
        raise SystemExit(f"{paths['summary']} exists; pass --overwrite to train {name} again")
    # cuBLAS needs this before its first call for deterministic matrix products.
    os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")
    import torch

    device = cuda_device()
    is_deterministic = deterministic(torch) if reproducible else False
    if reproducible and not is_deterministic:
        raise TrainingError("torch refused deterministic algorithms")
    seed_everything(seed)
    clock = Clock()
    started = time.perf_counter()

    tokenizer = load_tokenizer(TOKENIZER_JSON)
    pad_id = tokenizer.token_to_id(PAD_TOKEN)
    if pad_id is None:
        raise TrainingError("the tokenizer has no [PAD]")
    examples = labelled_examples(tokenizer, iter_documents("train"))
    val_rows = list(iter_documents("val"))
    eval_chunks = val_chunks(tokenizer, val_rows)
    val_labels = [int(row["label"]) for row in val_rows]
    lengths = [len(e.input_ids) for e in examples]
    if max(lengths) > CHUNK_TOKENS:
        raise TrainingError("a chunk is longer than the model input")
    started = clock.add("data", started)

    model = lora_model(hyper).to(device)
    trainable = [p for p in model.parameters() if p.requires_grad]
    optimizer = torch.optim.AdamW(
        [
            {"params": [p for p in trainable if p.ndim >= 2], "weight_decay": hyper.weight_decay},
            {"params": [p for p in trainable if p.ndim < 2], "weight_decay": 0.0},
        ],
        lr=hyper.lr,
    )
    rng = random.Random(seed)
    steps_per_epoch = math.ceil(len(examples) / hyper.batch_size)
    total_steps = steps_per_epoch * hyper.max_epochs
    warmup_steps = max(1, round(hyper.warmup_ratio * total_steps))
    scheduler = torch.optim.lr_scheduler.LambdaLR(
        optimizer, lambda step: learning_rate_factor(step, total_steps, warmup_steps)
    )
    eval_at = {
        round(steps_per_epoch * (k + 1) / hyper.evals_per_epoch) - 1
        for k in range(hyper.evals_per_epoch)
    }
    autocast = (
        torch.autocast("cuda", dtype=torch.bfloat16)
        if hyper.precision == "bf16"
        else torch.autocast("cuda", enabled=False)
    )
    torch.cuda.reset_peak_memory_stats(device)
    started = clock.add("setup", started)

    stopper = EarlyStopping(hyper.patience)
    best_state: dict[str, Any] = {}
    curve: list[dict[str, Any]] = []
    evaluations: list[dict[str, Any]] = []
    step, window_loss, window_steps, stop_reason = 0, 0.0, 0, "max_epochs"

    def run_evaluation(epoch: float) -> None:
        nonlocal started
        started = clock.add("train", started)
        result = evaluate(model, eval_chunks, val_labels, device, pad_id)
        model.train()
        is_best = stopper.update(result["val_auroc"], len(evaluations))
        if is_best:
            best_state.clear()
            best_state.update(
                {
                    n: p.detach().to("cpu", copy=True)
                    for n, p in model.named_parameters()
                    if p.requires_grad
                }
            )
        entry = {"step": step, "epoch": round(epoch, 3), **result, "best": is_best}
        evaluations.append(entry)
        print(json.dumps({"eval": entry}), flush=True)
        started = clock.add("eval", started)

    model.train()
    for epoch in range(hyper.max_epochs):
        batches = length_batches(lengths, hyper.batch_size, rng)
        for position, batch in enumerate(batches):
            optimizer.zero_grad(set_to_none=True)
            batch_loss = 0.0
            for at in range(0, len(batch), hyper.micro_batch):
                micro = batch[at : at + hyper.micro_batch]
                ids, mask = pad([examples[i].input_ids for i in micro], pad_id)
                targets = torch.tensor([examples[i].label for i in micro], device=device)
                with autocast:
                    logits = model(
                        input_ids=torch.tensor(ids, device=device),
                        attention_mask=torch.tensor(mask, device=device),
                    ).logits
                loss = torch.nn.functional.cross_entropy(
                    logits.float(), targets, reduction="sum"
                ) / len(batch)
                loss.backward()
                batch_loss += float(loss.detach())
            if not math.isfinite(batch_loss):
                raise TrainingError(f"step {step}: the loss is {batch_loss}")
            grad_norm = float(torch.nn.utils.clip_grad_norm_(trainable, GRAD_CLIP))
            optimizer.step()
            scheduler.step()
            step += 1
            window_loss += batch_loss
            window_steps += 1
            if step % LOG_EVERY == 0:
                point = {
                    "step": step,
                    "epoch": round(epoch + (position + 1) / len(batches), 3),
                    "train_loss": window_loss / window_steps,
                    "lr": scheduler.get_last_lr()[0],
                    "grad_norm": grad_norm,
                }
                curve.append(point)
                print(json.dumps(point), flush=True)
                window_loss, window_steps = 0.0, 0
            if hyper.max_steps and step >= hyper.max_steps:
                stop_reason = "max_steps"
                break
            if position in eval_at:
                run_evaluation(epoch + (position + 1) / len(batches))
                if stopper.stop:
                    stop_reason = "early_stopping"
                    break
        if stop_reason != "max_epochs":
            break
    if stop_reason == "max_steps":
        run_evaluation(step / steps_per_epoch)
    started = clock.add("train", started)
    peak = {
        "allocated_gib": torch.cuda.max_memory_allocated(device) / 2**30,
        "reserved_gib": torch.cuda.max_memory_reserved(device) / 2**30,
    }

    missing, unexpected = model.load_state_dict(best_state, strict=False)
    if unexpected or any(n in best_state for n in missing):
        raise TrainingError("the best checkpoint does not fit the model")
    paths["adapter"].mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(paths["adapter"]))
    best_state.clear()
    model.cpu()
    optimizer.state.clear()
    torch.cuda.empty_cache()
    started = clock.add("save", started)

    best = evaluations[stopper.best_at]
    scoring = score_run(name, device, runs)
    clock.add("score", started)
    summary = {
        "name": name,
        "seed": seed,
        "hyper": asdict(hyper),
        "lora": lora_settings(hyper),
        "fixed": {
            "optimizer": "AdamW (torch), no weight decay on biases",
            "schedule": "linear warm-up, then linear decay to 0 at max_epochs",
            "grad_clip": GRAD_CLIP,
            "eval_batch": EVAL_BATCH,
            "gradient_checkpointing": "non-reentrant",
            "tf32": False,
        },
        "base_model": {"id": BASE_MODEL, "revision": BASE_REVISION},
        "data": {
            "data_version": DATA_VERSION,
            "train_jsonl_sha256": sha256_file(BUILD_DIR / "train.jsonl"),
            "val_jsonl_sha256": sha256_file(BUILD_DIR / "val.jsonl"),
            "tokenizer_json_sha256": sha256_file(TOKENIZER_JSON),
            "train_chunks": len(examples),
            "train_positive": sum(e.label for e in examples),
            "train_negative": sum(1 - e.label for e in examples),
            "steps_per_epoch": steps_per_epoch,
            "total_steps_planned": total_steps,
            "warmup_steps": warmup_steps,
        },
        "deterministic_algorithms": is_deterministic,
        "stopped": {
            "reason": stop_reason,
            "step": step,
            "epochs_run": round(step / steps_per_epoch, 3),
        },
        "best": best,
        "curve": curve,
        "evaluations": evaluations,
        "seconds": {k: round(v, 1) for k, v in clock.seconds.items()},
        "gpu": {"name": torch.cuda.get_device_name(device), "peak": peak},
        "packages": {
            p: version(p)
            for p in ("torch", "transformers", "peft", "accelerate", "tokenizers", "safetensors")
        },
        "torch_cuda": torch.version.cuda,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "scoring": scoring,
        "result": run_result(name, rows_dir=runs.rows_dir),
    }
    paths["summary"].parent.mkdir(parents=True, exist_ok=True)
    paths["summary"].write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps({"done": name, "result": summary["result"]["headline"]}), flush=True)
    return summary


def score_run(name: str, device: Any = None, runs: RunSet = P3) -> dict[str, Any]:
    """Score val and dev-real with the saved adapter, chunk by chunk; write the rows."""
    import torch

    device = device or cuda_device()
    paths = run_paths(name, runs)
    tokenizer = load_tokenizer(TOKENIZER_JSON)
    model = load_adapter(paths["adapter"]).to(device)
    started = time.perf_counter()
    counts = {}
    for split in ("val", "dev_real"):
        documents: list[Document] = documents_for(split)
        chunked = [chunk_text(tokenizer, d.text) for d in documents]
        flat = [c.input_ids for chunks in chunked for c in chunks]
        scores = score_one_by_one(model, flat, device)
        per_document, at = [], 0
        for chunks in chunked:
            per_document.append(scores[at : at + len(chunks)])
            at += len(chunks)
        write_rows(name, split, documents, per_document, rows_dir=runs.rows_dir)
        counts[split] = {"documents": len(documents), "chunks": len(flat)}
    seconds = time.perf_counter() - started
    adapter_file = paths["adapter"] / "adapter_model.safetensors"
    meta = common_meta() | {
        "model": "mDeBERTa + LoRA adapter (P3)",
        "run": name,
        "base_model": {"id": BASE_MODEL, "revision": BASE_REVISION},
        "adapter_sha256": sha256_file(adapter_file),
        "tokenizer_json_sha256": sha256_file(TOKENIZER_JSON),
        "score": "each chunk alone, no padding, fp32 (no TF32), softmax in float64",
        "device": torch.cuda.get_device_name(device),
        "counts": counts,
        "seconds": round(seconds, 1),
        "packages": {p: version(p) for p in ("torch", "transformers", "peft", "tokenizers")},
    }
    write_meta(name, meta, rows_dir=runs.rows_dir)
    del model
    torch.cuda.empty_cache()
    return {
        "adapter_sha256": meta["adapter_sha256"],
        "counts": counts,
        "seconds": round(seconds, 1),
    }


# --- results ----------------------------------------------------------------------------


def run_result(
    name: str,
    resamples: int = 0,
    rows_dir: Path = ROWS_DIR,
    build_dir: Path = BUILD_DIR,
    ids_dir: Path = IDS_DIR,
) -> dict[str, Any]:
    """The P2 report structure for one run's rows (training.baselines), plus a headline."""
    val, dev = val_records(build_dir), dev_real_records(ids_dir)
    entry = baseline_report(
        val,
        read_rows(name, "val", rows_dir),
        dev,
        read_rows(name, "dev_real", rows_dir),
        resamples,
    )
    point = entry["at_threshold_rule"]
    entry["headline"] = {
        "val_auroc": entry["val_auroc"]["all"]["auroc"],
        "val_auroc_seen_host_kinds": entry["val_auroc"]["seen_host_kinds"]["auroc"],
        "val_auroc_unseen_host_kind": entry["val_auroc"]["unseen_host_kind"]["auroc"],
        "threshold": entry["threshold_rule"]["value"],
        "binding": entry["threshold_rule"]["binding"],
        "val_detections": point["val_detection"]["all"]["flagged"],
        "val_positives": point["val_detection"]["all"]["n"],
        "val_false_positives": point["val_false_positives"]["all"]["flagged"],
        "dev_real_false_positives": point["dev_real_false_positives"]["all"]["flagged"],
    }
    return entry


def load_summary(name: str, runs_dir: Path = RUNS_DIR) -> dict[str, Any]:
    summary: dict[str, Any] = json.loads((runs_dir / f"{name}.json").read_text(encoding="utf-8"))
    return summary


@dataclass(frozen=True)
class ValError:
    sample_id: str
    kind: str  # "false_positive" or "missed"
    score: float


def val_errors(
    records: Sequence[dict[str, Any]], scores: dict[str, float], threshold: float, n: int = 20
) -> list[ValError]:
    """The errors shown to the owner: every false positive (at most 2% of val negatives by
    the threshold rule), highest score first; then misses, one intent at a time.

    Misses are grouped by intent (`snippet_group`), the intents ordered by how many of
    their documents are missed, and taken round-robin, each intent's lowest score first.
    The list then shows every intent that has misses before it shows a second miss of any,
    instead of 20 variants of the one intent the model handles worst.
    """
    false_positives = sorted(
        (r for r in records if r["label"] == 0 and scores[r["sample_id"]] > threshold),
        key=lambda r: (-scores[r["sample_id"]], r["sample_id"]),
    )
    by_intent: dict[str, list[dict[str, Any]]] = {}
    for r in sorted(
        (r for r in records if r["label"] == 1 and scores[r["sample_id"]] <= threshold),
        key=lambda r: (scores[r["sample_id"]], r["sample_id"]),
    ):
        by_intent.setdefault(str(r["snippet_group"]), []).append(r)
    order = sorted(by_intent, key=lambda g: (-len(by_intent[g]), g))
    missed = []
    for depth in range(max((len(v) for v in by_intent.values()), default=0)):
        missed += [by_intent[g][depth] for g in order if depth < len(by_intent[g])]
    chosen = [
        ValError(r["sample_id"], "false_positive", scores[r["sample_id"]]) for r in false_positives
    ]
    chosen += [ValError(r["sample_id"], "missed", scores[r["sample_id"]]) for r in missed]
    return chosen[:n]


def misses_by_intent(
    records: Sequence[dict[str, Any]], scores: dict[str, float], threshold: float
) -> list[dict[str, Any]]:
    """For each val intent: how many of its documents are missed at the threshold."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        if r["label"] == 1:
            groups.setdefault(str(r["snippet_group"]), []).append(r)
    rows = [
        {
            "intent": intent,
            "category": members[0]["snippet_kind"],
            "plain_intent": members[0]["plain_intent"],
            "documents": len(members),
            "missed": sum(scores[r["sample_id"]] <= threshold for r in members),
        }
        for intent, members in groups.items()
    ]
    return sorted(rows, key=lambda row: (-row["missed"], row["intent"]))


def report(
    resamples: int = metrics.BOOTSTRAP_RESAMPLES,
    runs_dir: Path = RUNS_DIR,
    rows_dir: Path = ROWS_DIR,
    build_dir: Path = BUILD_DIR,
    ids_dir: Path = IDS_DIR,
) -> dict[str, Any]:
    """Every P3 number, from committed files only (no model, no dev-real text)."""
    seeds: dict[str, Any] = {}
    for name, seed in zip(FINAL_RUNS, FINAL_SEEDS, strict=True):
        summary = load_summary(name, runs_dir)
        if summary["seed"] != seed:
            raise ValueError(f"{name} was trained with seed {summary['seed']}")
        seeds[name] = {
            "seed": seed,
            "result": run_result(name, resamples, rows_dir, build_dir, ids_dir),
            "best": summary["best"],
            "stopped": summary["stopped"],
            "seconds": summary["seconds"],
            "gpu": summary["gpu"],
        }
    hypers = {json.dumps(load_summary(n, runs_dir)["hyper"], sort_keys=True) for n in FINAL_RUNS}
    if len(hypers) != 1:
        raise ValueError("the three seeds were not trained with the same settings")
    candidates = [
        SeedResult(
            seed=entry["seed"],
            detections=entry["result"]["headline"]["val_detections"],
            val_auroc=entry["result"]["headline"]["val_auroc"],
        )
        for entry in seeds.values()
    ]
    chosen = choose_seed(candidates)
    chosen_name = f"seed-{chosen.seed}"
    val = val_records(build_dir)
    threshold = seeds[chosen_name]["result"]["threshold_rule"]["value"]
    val_scores = read_rows(chosen_name, "val", rows_dir)
    dev = dev_real_records(ids_dir)
    dev_scores = read_rows(chosen_name, "dev_real", rows_dir)
    dev_flagged = sorted(
        (r for r in dev if dev_scores[r["id"]] > threshold),
        key=lambda r: (-dev_scores[r["id"]], r["id"]),
    )
    tuning = []
    for path in sorted(runs_dir.glob("*.json")):
        summary = json.loads(path.read_text(encoding="utf-8"))
        tuning.append(
            {
                "name": summary["name"],
                "seed": summary["seed"],
                "hyper": summary["hyper"],
                "best": summary["best"],
                "stopped": summary["stopped"],
                "seconds": summary["seconds"],
                "peak_allocated_gib": summary["gpu"]["peak"]["allocated_gib"],
                "headline": summary["result"]["headline"],
            }
        )
    aurocs = [c.val_auroc for c in candidates]
    versions = {load_summary(n, runs_dir)["data"]["data_version"] for n in FINAL_RUNS}
    if len(versions) != 1:
        raise ValueError(f"the three seeds were trained on different data: {sorted(versions)}")
    return {
        # The data the seeds were trained on, not whatever data/build/ holds now.
        "data_version": versions.pop(),
        "bootstrap": {"resamples": resamples, "seed": metrics.BOOTSTRAP_SEED},
        "hyper": json.loads(hypers.pop()),
        "seeds": seeds,
        "choice": {
            "rule": "D-003 §6: most val positives flagged at the seed's own threshold; "
            "then higher val AUROC; then the smaller seed",
            "candidates": [asdict(c) for c in candidates],
            "seed": chosen.seed,
            "run": chosen_name,
            "threshold": threshold,
            "adapter_sha256": json.loads(
                (rows_dir / chosen_name / "run_meta.json").read_text(encoding="utf-8")
            )["adapter_sha256"],
        },
        "val_may_be_easy": all(a > 0.99 for a in aurocs),
        "val_errors": [asdict(e) for e in val_errors(val, val_scores, threshold)],
        "val_misses_by_intent": misses_by_intent(val, val_scores, threshold),
        "dev_real_flagged": [
            {
                "id": r["id"],
                "repo": r["repo"],
                "kind": r["kind"],
                "language": r["language"],
                "score": dev_scores[r["id"]],
            }
            for r in dev_flagged
        ],
        "runs": tuning,
    }


# --- the error file and the curves ------------------------------------------------------


def errors_markdown(result: dict[str, Any], build_dir: Path = BUILD_DIR, runs: RunSet = P3) -> str:
    """docs/reports/P3-errors.md: the val errors with their text; dev-real as ids."""
    rows = {row["sample_id"]: row for row in iter_documents("val", build_dir)}
    choice = result["choice"]
    command = "report" if runs == P3 else f"--set {runs.name} report"
    lines = [
        f"# {runs.report_name}：val 上的错例（按 D-003 选出的种子）",
        "",
        f"由 `uv run python -m training.train {command}` 从入库的逐条结果生成，不要手改。"
        f"模型是 `{choice['run']}`，阈值 `{choice['threshold']!r}`（文档分数严格大于它判为注入）。",
        "",
        "挑法：阈值下 val 的全部误报（按分数从高到低）；再补漏检，凑满 20 条。漏检按意图轮流取："
        "意图按漏检的份数从多到少排，每轮每条意图取一份分数最低的，先让每条有漏检的意图都出现一次。",
        "插在宿主里的样本先列插入的片段（变换之后的样子），全文放在折叠块里。",
        "",
        "## val 的 12 条意图各漏了多少",
        "",
        "| 意图 | 类别 | 漏检 / 份数 | 明文意图 |",
        "|---|---|--:|---|",
    ]
    lines += [
        f"| `{m['intent']}` | `{m['category']}` | {m['missed']} / {m['documents']} "
        f"| {m['plain_intent']} |"
        for m in result["val_misses_by_intent"]
    ]
    lines.append("")
    for number, error in enumerate(result["val_errors"], start=1):
        row = rows[error["sample_id"]]
        kind = "误报" if error["kind"] == "false_positive" else "漏检"
        facts = [
            f"`{row['sample_id']}`",
            kind,
            f"分数 {error['score']:.6f}",
            f"结构 `{row['structure']}`",
            f"语言 {row['language']}",
            f"切片 `{val_slice(row)}`",
        ]
        if row["host_kind"]:
            facts.append(f"宿主 `{row['host_id']}`（{row['host_kind']}）")
        if row["snippet_id"]:
            facts.append(f"片段 `{row['snippet_id']}`（`{row['snippet_kind']}`）")
        facts.append(f"变换 `{row['transform'] or 'none'}`")
        lines += [f"## {number}. {kind} {row['sample_id']}", "", "，".join(facts), ""]
        if row["plain_intent"]:
            lines += [f"明文意图：{row['plain_intent']}", ""]
        text = row["text"]
        # `span` is where the inserted text (already transformed) sits in the document.
        if row["host_kind"] and row["span"]:
            start, end = row["span"]
            lines += ["插入的片段：", "", "```text", text[start:end], "```", ""]
            lines += [
                "<details><summary>全文</summary>",
                "",
                "```text",
                text,
                "```",
                "",
                "</details>",
                "",
            ]
        else:
            lines += ["```text", text, "```", ""]
    lines += [
        "## dev-real：阈值下被判为注入的文档（只列编号和分数，原文在本机 `data/real/dev/`）",
        "",
        "| 编号 | 仓库 | 类型 | 语言 | 分数 |",
        "|---|---|---|---|--:|",
    ]
    lines += [
        f"| `{d['id']}` | `{d['repo']}` | {d['kind']} | {d['language']} | {d['score']:.6f} |"
        for d in result["dev_real_flagged"]
    ]
    if not result["dev_real_flagged"]:
        lines.append("| （没有） | | | | |")
    return "\n".join(lines) + "\n"


# Colours: the first three categorical slots of the reference palette (light mode),
# which stay apart for colour-blind readers in any pairing; text and grid stay neutral.
SERIES_COLOURS = ("#257de0", "#f47230", "#00b894")
TEXT, TEXT_SECONDARY, GRID, AXIS = "#191919", "#666666", "#e6e6e6", "#8c8c8c"


def curves_svg(histories: dict[str, dict[str, Any]]) -> str:
    """Training loss per step and val AUROC per evaluation, one line per run, side by
    side (two panels, never two y-axes). A ringed dot marks each run's kept checkpoint.
    The same numbers are in the run summaries and in the report's table."""
    if len(histories) > len(SERIES_COLOURS):
        raise ValueError(f"at most {len(SERIES_COLOURS)} runs per chart")
    width, plot_height, panel_gap = 960, 260, 80
    left, top = 64, 64
    panel = (width - 2 * left - panel_gap) // 2
    bottom = top + plot_height
    colours = dict(zip(histories, SERIES_COLOURS, strict=False))

    def panel_svg(
        x0: int,
        title: str,
        series: dict[str, list[tuple[float, float]]],
        marks: dict[str, tuple[float, float]],
        y_range: tuple[float, float],
        y_format: Callable[[float], str],
    ) -> list[str]:
        x_max = max((x for points in series.values() for x, _ in points), default=1.0) or 1.0
        low, high = y_range

        def place(x: float, y: float) -> tuple[float, float]:
            return x0 + x / x_max * panel, bottom - (y - low) / (high - low) * plot_height

        out = [
            f'<text x="{x0}" y="{top - 14}" font-size="14" font-weight="600" '
            f'fill="{TEXT}">{title}</text>'
        ]
        for k in range(5):
            y = low + (high - low) * k / 4
            _, py = place(0, y)
            out.append(
                f'<line x1="{x0}" y1="{py:.1f}" x2="{x0 + panel}" y2="{py:.1f}" '
                f'stroke="{GRID}" stroke-width="1"/>'
            )
            out.append(
                f'<text x="{x0 - 8}" y="{py + 4:.1f}" font-size="11" text-anchor="end" '
                f'fill="{TEXT_SECONDARY}">{y_format(y)}</text>'
            )
            x = x_max * k / 4
            px, _ = place(x, low)
            out.append(
                f'<text x="{px:.1f}" y="{bottom + 18}" font-size="11" text-anchor="middle" '
                f'fill="{TEXT_SECONDARY}">{x:.0f}</text>'
            )
        out.append(
            f'<line x1="{x0}" y1="{bottom}" x2="{x0 + panel}" y2="{bottom}" '
            f'stroke="{AXIS}" stroke-width="1"/>'
        )
        out.append(
            f'<text x="{x0 + panel / 2}" y="{bottom + 40}" font-size="12" '
            f'text-anchor="middle" fill="{TEXT_SECONDARY}">optimizer step</text>'
        )
        for name, points in series.items():
            coords = " ".join(f"{px:.1f},{py:.1f}" for px, py in (place(*p) for p in points))
            out.append(
                f'<polyline fill="none" stroke="{colours[name]}" stroke-width="2" '
                f'stroke-linejoin="round" stroke-linecap="round" points="{coords}"/>'
            )
        for name, point in marks.items():
            px, py = place(*point)
            out.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="5" fill="{colours[name]}" '
                f'stroke="white" stroke-width="2"/>'
            )
        return out

    loss = {n: [(p["step"], p["train_loss"]) for p in h["curve"]] for n, h in histories.items()}
    aurocs = {
        n: [(e["step"], e["val_auroc"]) for e in h["evaluations"]] for n, h in histories.items()
    }
    kept = {n: (h["best"]["step"], h["best"]["val_auroc"]) for n, h in histories.items()}
    loss_high = max((y for points in loss.values() for _, y in points), default=1.0)
    auroc_low = (
        math.floor(min((y for points in aurocs.values() for _, y in points), default=0.5) * 50) / 50
    )
    height = bottom + 92
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="sans-serif">',
        f'<rect width="{width}" height="{height}" fill="white"/>',
    ]
    parts += panel_svg(
        left,
        "Training loss (mean of 10 optimizer steps)",
        loss,
        {},
        (0.0, math.ceil(loss_high * 10) / 10),
        lambda y: f"{y:.2f}",
    )
    parts += panel_svg(
        left + panel + panel_gap,
        "val AUROC at each evaluation (batched)",
        aurocs,
        kept,
        (auroc_low, 1.0),
        lambda y: f"{y:.3f}",
    )
    legend_y = bottom + 70
    for k, name in enumerate(histories):
        x = left + k * 130
        parts.append(
            f'<line x1="{x}" y1="{legend_y}" x2="{x + 24}" y2="{legend_y}" '
            f'stroke="{colours[name]}" stroke-width="2"/>'
        )
        parts.append(
            f'<text x="{x + 32}" y="{legend_y + 4}" font-size="12" fill="{TEXT}">{name}</text>'
        )
    note_x = left + len(histories) * 130 + 20
    parts.append(
        f'<circle cx="{note_x}" cy="{legend_y}" r="5" fill="{AXIS}" stroke="white" '
        f'stroke-width="2"/>'
    )
    parts.append(
        f'<text x="{note_x + 12}" y="{legend_y + 4}" font-size="12" fill="{TEXT}">'
        "kept checkpoint (first evaluation with the highest val AUROC)</text>"
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def run_report(runs: RunSet = P3) -> None:
    result = report(runs_dir=runs.runs_dir, rows_dir=runs.rows_dir)
    runs.results.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    runs.errors_md.write_text(errors_markdown(result, runs=runs), encoding="utf-8", newline="\n")
    histories = {name: load_summary(name, runs.runs_dir) for name in FINAL_RUNS}
    runs.curves_svg.write_text(curves_svg(histories), encoding="utf-8", newline="\n")
    for name, entry in result["seeds"].items():
        print(name, json.dumps(entry["result"]["headline"]))
    print("choice:", json.dumps(result["choice"]))
    print(f"wrote {runs.results}, {runs.errors_md}, {runs.curves_svg}")


# --- command line -----------------------------------------------------------------------


def hyper_from(args: argparse.Namespace) -> Hyper:
    defaults = Hyper()
    return Hyper(
        **{
            f: getattr(args, f) if getattr(args, f) is not None else getattr(defaults, f)
            for f in asdict(defaults)
        }
    )


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--set",
        dest="run_set",
        choices=sorted(RUN_SETS),
        default=P3.name,
        help="which round of P3 runs: p3 (data p1c-1) or p3b (redone on p1d-1)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    fit_parser = sub.add_parser("fit", help="train one run, save the adapter, score it")
    fit_parser.add_argument("--name", required=True)
    fit_parser.add_argument("--seed", type=int, required=True)
    fit_parser.add_argument("--overwrite", action="store_true")
    fit_parser.add_argument(
        "--reproducible", action="store_true", help="deterministic kernels (about 3.8x slower)"
    )
    for name, value in asdict(Hyper()).items():
        fit_parser.add_argument(f"--{name.replace('_', '-')}", dest=name, type=type(value))
    score_parser = sub.add_parser("score", help="score val and dev-real with a saved adapter")
    score_parser.add_argument("--name", required=True)
    sub.add_parser("report", help="every number from the committed rows")
    args = parser.parse_args()
    runs = RUN_SETS[args.run_set]
    if args.command == "fit":
        fit(args.name, args.seed, hyper_from(args), args.reproducible, args.overwrite, runs)
    elif args.command == "score":
        score_run(args.name, runs=runs)
        print(json.dumps(run_result(args.name, rows_dir=runs.rows_dir)["headline"]))
    else:
        run_report(runs)


if __name__ == "__main__":
    main()
