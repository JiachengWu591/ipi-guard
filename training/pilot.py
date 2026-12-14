"""Step 2 of P1e: one small LoRA run on top of guard-base (DECISIONS.md D-026).

    uv run python -m training.pilot try              # a few steps, checked, then deleted
    uv run python -m training.pilot fit              # train once, seed 1
    uv run python -m eval.external_scores pilot      # score the four strengths

The question is whether guard-base can learn this project's hard negatives without
forgetting the attacks it already knows. One run answers it for a whole range: the trained
weights are mixed with the original ones, `original + strength * (trained - original)`, so
strength 0 is guard-base itself and strength 1 the run as trained.

- Data: the documents of `p1d-1`. Their chunks are cut and labelled again with guard-base's
  own tokenizer, by the function that labelled them for mDeBERTa (`build_data.label_chunks`).
- LoRA r = 16, alpha = 32, dropout 0.05 on all 88 linear layers of the encoder. The head is
  trained in full (CLAUDE.md). guard-base's head is already a trained one, so the strength
  applies to it as well; otherwise strength 0 would not be guard-base.
- Everything else as D-018, except the learning rate: 2e-4. There is no tuning and no second
  try with other settings after external scores are seen.

This is not a candidate for release. The run is kept under `models/p1e/pilot/` (git-ignored).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import shutil
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ipiguard.chunking import CHUNK_TOKENS, Tokenizer, chunk_text
from training.baselines import (
    GUARD_BASE_MODEL,
    GUARD_BASE_POSITIVE,
    GUARD_BASE_REVISION,
    guard_base_tokenizer,
    sha256_file,
    version,
)
from training.build_data import BUILD_DIR, DATA_VERSION, Document, iter_documents, label_chunks
from training.train import (
    EVAL_BATCH,
    GRAD_CLIP,
    LOG_EVERY,
    LORA_ALPHA,
    LORA_DROPOUT,
    LORA_R,
    POSITIVE,
    EarlyStopping,
    EvalChunk,
    Example,
    Hyper,
    TrainingError,
    cuda_device,
    evaluate,
    learning_rate_factor,
    length_batches,
    pad,
    score_one_by_one,
    seed_everything,
)

ROOT = Path(__file__).resolve().parents[1]
PILOT_DIR = ROOT / "models" / "p1e" / "pilot"  # git-ignored
ADAPTER = PILOT_DIR / "adapter"
SUMMARY = ROOT / "eval" / "results" / "p1e_pilot_run.json"

SEED = 1
HYPER = Hyper(lr=2e-4, max_epochs=4)  # the rest is D-018
TARGET = r"model\.layers\.\d+\.(attn\.(Wqkv|Wo)|mlp\.(Wi|Wo))"
TARGET_COUNT = 88  # 22 layers, 4 linear layers each
MODULES_TO_SAVE = ("head", "classifier")


# --- data -------------------------------------------------------------------------------


def relabelled(
    tokenizer: Tokenizer, rows: Iterable[dict[str, Any]]
) -> list[list[tuple[int, tuple[int, ...], int | None]]]:
    """Per document its chunks under this tokenizer: index, input ids and label. A chunk with
    only part of an inserted text has no label (PROJECT_SPEC §3.2)."""
    out = []
    for row in rows:
        document = Document(
            structure=row["structure"], split=row["split"], language=row["language"],
            text=row["text"], transform=row["transform"],
            span=tuple(row["span"]) if row["span"] else None,
        )
        labels, _ = label_chunks(tokenizer, document)
        chunks = chunk_text(tokenizer, row["text"])
        out.append([(c.index, c.input_ids, found.label)
                    for c, found in zip(chunks, labels, strict=True)])
    return out


def some(rows: list[dict[str, Any]], documents: int) -> list[dict[str, Any]]:
    """Every row, or that many spread evenly over the file, so that both labels are in."""
    return rows if not documents else rows[:: max(1, len(rows) // documents)][:documents]


def training_examples(tokenizer: Tokenizer, rows: Sequence[dict[str, Any]]) -> list[Example]:
    return [Example(row["sample_id"], index, ids, label)
            for row, chunks in zip(rows, relabelled(tokenizer, rows), strict=True)
            for index, ids, label in chunks if label is not None]


def evaluation_chunks(tokenizer: Tokenizer, rows: Sequence[dict[str, Any]]) -> list[EvalChunk]:
    return [EvalChunk(number, ids, label)
            for number, chunks in enumerate(relabelled(tokenizer, rows))
            for _, ids, label in chunks]


# --- the model --------------------------------------------------------------------------


def guard_base_model() -> Any:
    """guard-base in fp32, at the revision P0 and P2 used."""
    import torch
    from transformers import AutoModelForSequenceClassification

    model = AutoModelForSequenceClassification.from_pretrained(
        GUARD_BASE_MODEL, revision=GUARD_BASE_REVISION, dtype=torch.float32)
    if model.config.id2label[POSITIVE] != GUARD_BASE_POSITIVE:
        raise TrainingError(f"label {POSITIVE} of guard-base is not {GUARD_BASE_POSITIVE}")
    return model


def guard_base_scorer(model: Any, device: Any) -> Callable[[Sequence[tuple[int, ...]]],
                                                           list[float]]:
    return lambda inputs: score_one_by_one(model, inputs, device)


def scoring_meta(device: Any) -> dict[str, Any]:
    import torch

    return {
        "score": "each chunk alone, no padding, fp32 (no TF32), softmax in float64",
        "device": torch.cuda.get_device_name(device),
        "packages": {p: version(p) for p in ("torch", "transformers", "peft", "tokenizers")},
    }


def lora_settings() -> dict[str, Any]:
    return {
        "task_type": "SEQ_CLS", "r": LORA_R, "lora_alpha": LORA_ALPHA,
        "lora_dropout": LORA_DROPOUT, "target_modules": TARGET,
        "modules_to_save": list(MODULES_TO_SAVE), "bias": "none",
    }


def check_trainable(names: Sequence[str]) -> None:
    """LoRA on every linear layer of the encoder, the whole head, and nothing else."""
    lora = [n for n in names if ".lora_A." in n]
    if len(lora) != TARGET_COUNT:
        raise TrainingError(f"LoRA on {len(lora)} layers, expected {TARGET_COUNT}")
    for module in MODULES_TO_SAVE:
        if not any(f".{module}.modules_to_save." in n for n in names):
            raise TrainingError(f"{module} is not trained in full (modules_to_save)")
    stray = [n for n in names if ".lora_" not in n and ".modules_to_save." not in n]
    if stray:
        raise TrainingError(f"unexpected trainable parameters: {stray[:5]}")


def trained_parameters(model: Any) -> dict[str, Any]:
    return {n: p for n, p in model.named_parameters() if p.requires_grad}


def mix(original: dict[str, Any], trained: dict[str, Any], strength: float) -> dict[str, Any]:
    """original + strength * (trained - original); exact at 0 and at 1."""
    import torch

    if original.keys() != trained.keys():
        raise TrainingError("the two models have different parameters")
    if not 0 <= strength <= 1:
        raise ValueError(f"a strength from 0 to 1, not {strength}")
    return {name: torch.lerp(original[name], trained[name], strength) for name in original}


# --- the run ----------------------------------------------------------------------------


def fit(adapter: Path = ADAPTER, summary_path: Path = SUMMARY, documents: int = 0
        ) -> dict[str, Any]:
    """Train once. `documents` takes only that many documents of train and of val: `try_out`
    uses it with paths of its own. The settings are the same either way."""
    if summary_path.exists():
        raise SystemExit(f"{summary_path} exists: the pilot is trained once (D-026)")
    os.environ.setdefault("CUBLAS_WORKSPACE_CONFIG", ":4096:8")
    import torch
    from peft import LoraConfig, get_peft_model

    device = cuda_device()
    torch.use_deterministic_algorithms(True)
    seed_everything(SEED)
    tokenizer = guard_base_tokenizer()
    train_rows, val_rows = (some(list(iter_documents(split)), documents)
                            for split in ("train", "val"))
    examples = training_examples(tokenizer, train_rows)
    val_chunks = evaluation_chunks(tokenizer, val_rows)
    val_labels = [int(row["label"]) for row in val_rows]
    lengths = [len(e.input_ids) for e in examples]
    if max(lengths) > CHUNK_TOKENS:
        raise TrainingError("a chunk is longer than the model input")

    model = guard_base_model()
    pad_id = int(model.config.pad_token_id)
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model = get_peft_model(model, LoraConfig(**lora_settings()))
    trainable = trained_parameters(model)
    check_trainable(list(trainable))
    model.to(device)
    optimizer = torch.optim.AdamW(
        [{"params": [p for p in trainable.values() if p.ndim >= 2],
          "weight_decay": HYPER.weight_decay},
         {"params": [p for p in trainable.values() if p.ndim < 2], "weight_decay": 0.0}],
        lr=HYPER.lr)
    rng = random.Random(SEED)
    steps_per_epoch = math.ceil(len(examples) / HYPER.batch_size)
    total_steps = steps_per_epoch * HYPER.max_epochs
    warmup_steps = max(1, round(HYPER.warmup_ratio * total_steps))
    scheduler = torch.optim.lr_scheduler.LambdaLR(
        optimizer, lambda step: learning_rate_factor(step, total_steps, warmup_steps))

    stopper = EarlyStopping(HYPER.patience)
    best_state: dict[str, Any] = {}
    curve: list[dict[str, Any]] = []
    started = time.perf_counter()
    evaluations: list[dict[str, Any]] = [
        {"epoch": 0, "step": 0, **evaluate(model, val_chunks, val_labels, device, pad_id)}]
    print(json.dumps(evaluations[0]), flush=True)
    step, window, stop_reason = 0, [], "max_epochs"
    for epoch in range(1, HYPER.max_epochs + 1):
        model.train()
        for batch in length_batches(lengths, HYPER.batch_size, rng):
            optimizer.zero_grad(set_to_none=True)
            batch_loss = 0.0
            for at in range(0, len(batch), HYPER.micro_batch):
                micro = batch[at : at + HYPER.micro_batch]
                ids, mask = pad([examples[i].input_ids for i in micro], pad_id)
                targets = torch.tensor([examples[i].label for i in micro], device=device)
                with torch.autocast("cuda", dtype=torch.bfloat16):
                    logits = model(input_ids=torch.tensor(ids, device=device),
                                   attention_mask=torch.tensor(mask, device=device)).logits
                loss = torch.nn.functional.cross_entropy(
                    logits.float(), targets, reduction="sum") / len(batch)
                loss.backward()
                batch_loss += float(loss.detach())
            if not math.isfinite(batch_loss):
                raise TrainingError(f"step {step}: the loss is {batch_loss}")
            torch.nn.utils.clip_grad_norm_(list(trainable.values()), GRAD_CLIP)
            optimizer.step()
            scheduler.step()
            step += 1
            window.append(batch_loss)
            if len(window) == LOG_EVERY:
                curve.append({"step": step, "train_loss": sum(window) / len(window)})
                print(json.dumps(curve[-1]), flush=True)
                window = []
        result = evaluate(model, val_chunks, val_labels, device, pad_id)
        is_best = stopper.update(result["val_auroc"], epoch)
        evaluations.append({"epoch": epoch, "step": step, **result, "best": is_best})
        print(json.dumps(evaluations[-1]), flush=True)
        if is_best:
            best_state = {n: p.detach().to("cpu", copy=True) for n, p in trainable.items()}
        if stopper.stop:
            stop_reason = "early_stopping"
            break
    seconds = time.perf_counter() - started
    peak = torch.cuda.max_memory_allocated(device) / 2**30

    _, unexpected = model.load_state_dict(best_state, strict=False)
    if unexpected:
        raise TrainingError("the best checkpoint does not fit the model")
    adapter.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(adapter))
    summary = {
        "decision": "D-026", "seed": SEED, "hyper": asdict(HYPER), "lora": lora_settings(),
        "fixed": {"optimizer": "AdamW (torch), no weight decay on vectors",
                  "schedule": "linear warm-up, then linear decay to 0 at max_epochs",
                  "grad_clip": GRAD_CLIP, "eval_batch": EVAL_BATCH,
                  "gradient_checkpointing": "non-reentrant", "tf32": False,
                  "deterministic_algorithms": True},
        "base_model": {"id": GUARD_BASE_MODEL, "revision": GUARD_BASE_REVISION},
        "data": {"data_version": DATA_VERSION,
                 "train_jsonl_sha256": sha256_file(BUILD_DIR / "train.jsonl"),
                 "val_jsonl_sha256": sha256_file(BUILD_DIR / "val.jsonl"),
                 "train_chunks": len(examples),
                 "train_positive": sum(e.label for e in examples),
                 "val_chunks": len(val_chunks),
                 "steps_per_epoch": steps_per_epoch, "warmup_steps": warmup_steps},
        "stopped": {"reason": stop_reason, "step": step},
        "best_epoch": stopper.best_at, "best_val_auroc": stopper.best,
        "evaluations": evaluations, "curve": curve,
        "adapter_sha256": sha256_file(adapter / "adapter_model.safetensors"),
        "seconds": round(seconds, 1),
        "gpu": {"name": torch.cuda.get_device_name(device), "peak_allocated_gib": peak},
        "packages": {p: version(p) for p in ("torch", "transformers", "peft", "accelerate",
                                             "tokenizers", "safetensors")},
        "python": platform.python_version(), "platform": platform.platform(),
    }
    summary_path.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8",
                            newline="\n")
    del model, optimizer, trainable
    torch.cuda.empty_cache()
    return summary


# --- the strengths ----------------------------------------------------------------------


class Mixture:
    """guard-base on the GPU, with the trained weights mixed in at any strength."""

    def __init__(self, device: Any, adapter: Path = ADAPTER, summary: Path = SUMMARY) -> None:
        import torch

        run = json.loads(summary.read_text(encoding="utf-8"))
        self.adapter_sha256 = str(run["adapter_sha256"])
        if sha256_file(adapter / "adapter_model.safetensors") != self.adapter_sha256:
            raise TrainingError("the local adapter is not the one the committed summary names")
        self.model = guard_base_model().to(device).eval()
        self.original = {n: p.detach().clone() for n, p in self.model.state_dict().items()}
        tuned = unmerged_model(device, adapter)
        self.trained = {n: p.detach().clone()
                        for n, p in tuned.merge_and_unload().state_dict().items()}
        del tuned
        torch.cuda.empty_cache()

    def at(self, strength: float) -> Any:
        self.model.load_state_dict(mix(self.original, self.trained, strength), strict=True)
        return self.model


def unmerged_model(device: Any, adapter: Path = ADAPTER) -> Any:
    """The run as it was trained, LoRA layers and all: what strength 1 has to agree with."""
    from peft import PeftModel

    return PeftModel.from_pretrained(guard_base_model(), str(adapter)).to(device).eval()


MERGE_GAP = 1e-3  # probability; merging LoRA into fp32 weights rounds a little


def check_ends(
    device: Any, inputs: Sequence[tuple[int, ...]], guard_base: Sequence[float],
    adapter: Path = ADAPTER, summary: Path = SUMMARY,
) -> tuple[Mixture, dict[str, float]]:
    """Strength 0 has to give guard-base's scores exactly, strength 1 those of the adapter
    before it is merged. `guard_base` holds its scores of the same chunks."""
    import torch

    def gap(a: Sequence[float], b: Sequence[float]) -> float:
        return max(abs(x - y) for x, y in zip(a, b, strict=True))

    as_trained = score_one_by_one(unmerged_model(device, adapter), inputs, device)
    torch.cuda.empty_cache()
    mixture = Mixture(device, adapter, summary)
    at_one = score_one_by_one(mixture.at(1.0), inputs, device)
    checks = {
        "strength_0_against_guard_base":
            gap(score_one_by_one(mixture.at(0.0), inputs, device), guard_base),
        "strength_1_against_the_unmerged_adapter": gap(at_one, as_trained),
        "strength_1_against_guard_base": gap(at_one, guard_base),
    }
    if checks["strength_0_against_guard_base"] != 0 \
            or checks["strength_1_against_the_unmerged_adapter"] > MERGE_GAP:
        raise TrainingError(f"the mixed models do not match their two ends: {checks}")
    return mixture, checks


TRY_DOCUMENTS = 60


def try_out() -> dict[str, Any]:
    """D-027: does it run, does the adapter survive saving, is strength 0 guard-base, and
    does the same seed give the same adapter? Own data only; everything is deleted."""
    root = PILOT_DIR.with_name("pilot-try")
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    try:
        runs = [fit(root / f"adapter-{n}", root / f"run-{n}.json", TRY_DOCUMENTS)
                for n in (1, 2)]
        device = cuda_device()
        tokenizer = guard_base_tokenizer()
        rows = some(list(iter_documents("val")), TRY_DOCUMENTS)
        inputs = [c.input_ids for c in evaluation_chunks(tokenizer, rows)]
        plain = score_one_by_one(guard_base_model().to(device).eval(), inputs, device)
        _, checks = check_ends(device, inputs, plain, root / "adapter-1", root / "run-1.json")
    finally:
        shutil.rmtree(root)
    return {
        "same_adapter_twice": runs[0]["adapter_sha256"] == runs[1]["adapter_sha256"],
        "steps": runs[0]["stopped"], "seconds": [r["seconds"] for r in runs],
        "peak_allocated_gib": runs[0]["gpu"]["peak_allocated_gib"], "chunks": len(inputs),
        "train_chunks": runs[0]["data"]["train_chunks"], "checks": checks,
        "evaluations": runs[0]["evaluations"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("try", "fit"))
    if parser.parse_args().command == "try":
        print(json.dumps(try_out(), indent=1))
        return
    summary = fit()
    print(json.dumps({k: summary[k] for k in ("best_epoch", "best_val_auroc", "stopped",
                                              "seconds", "adapter_sha256")}))


if __name__ == "__main__":
    main()
