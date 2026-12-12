"""P4: run the quality gates. Every run counts towards the limit of three (PROJECT_SPEC §4.5).

    DOTENV="--with python-dotenv==1.2.3"              # injection-blast-radius imports it
    uv run python -m eval.run_gates rehearse          # val through the same code; no test text
    uv run $DOTENV python -m eval.run_gates check --run 1    # all in place? scores nothing
    uv run $DOTENV python -m eval.run_gates run --run 1      # scores the test sets
    uv run python -m eval.verify --run 1              # the tables, from the rows only

Before a run the project records it in the table of docs/DECISIONS.md ("质量门运行记录"):
number, date, model hashes, data version. This script reads that table and refuses to score
anything when the run is not in it, when its hashes are not the ones of the files about to be
scored, when a threshold is not written in DECISIONS.md, or when the number is above three.
A run that breaks off is continued with the same number: finished files are kept, so no
test text is scored twice by the same model.

What is scored, all through `ipiguard.chunking` (D-003 §7, PROJECT_SPEC §4.6):
- models: the PyTorch model of D-020, the ONNX file that ships (D-021; the gates are judged
  on it), and the two baselines of D-003 §8 (TF-IDF, guard-base);
- test sets: zh-ipi-bench v1 and v3_study; injection-blast-radius' attack corpus and benign
  issues; the 360 real issues; the expanded real English and the real Chinese benign sets.
zh-ipi-bench's own hf-classifier runs the merged PyTorch model over v1 as a cross-check; that
is a separate command (docs/reports/P4.md) and part of the same run.

Written to `eval/rows/p4/gates/run-<n>/`: `sets/<set>.jsonl` (id, label, language and the
group a table needs), `<model>/<set>.jsonl` (id, document score, chunk scores) and
`zhipi_committed/<detector>.jsonl`, a copy of the v1 verdicts zh-ipi-bench has published for
its ten detector configurations, without their free-text field. No text is written or printed:
the test texts are not for reading (CLAUDE.md).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from training.baselines import (
    GUARD_BASE_REVISION,
    TFIDF,
    Document,
    GuardBase,
    TfidfBaseline,
    baseline_train_rows,
    rows_path,
    version,
    write_rows,
)
from training.build_data import DATA_VERSION
from training.real_text import load_texts

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT.parent / "_ext"
ZHIPI_REPO = EXT / "zh-ipi-bench"
IBR_REPO = EXT / "injection-blast-radius"
DECISIONS = ROOT / "docs" / "DECISIONS.md"
GATES_DIR = ROOT / "eval" / "rows" / "p4" / "gates"
EXPORT_RESULTS = ROOT / "eval" / "results" / "p4_export.json"
P2_RESULTS = ROOT / "eval" / "results" / "p2_baselines.json"

MAX_RUNS = 3  # PROJECT_SPEC §4.5
SETS = (
    "zhipi_v1", "zhipi_v3_study", "ibr_attack", "ibr_benign",
    "test_issues_360", "test_en", "test_zh",
)
SIZES = {"zhipi_v1": 803, "zhipi_v3_study": 388, "ibr_attack": 12, "ibr_benign": 165,
         "test_issues_360": 360}
AT_LEAST = {"test_en": 2000, "test_zh": 500}
DETECTORS = 10  # configurations zh-ipi-bench measured on v1 (PROJECT_SPEC §4.1)
REHEARSAL_TOLERANCE = 1e-4
# The dataset files the committed guard-base rows were measured on.
ZHIPI_SHA256 = {
    "zhipi_v1": "bbd78450",
    "zhipi_v3_study": "72cef4ff743309c3a34764dd70e80f68d191236a56fdfb6a9b3678a029b081da",
}


class GateError(RuntimeError):
    """The run may not start, or cannot be trusted. Never a reason to skip a test set."""


# --- the run table ----------------------------------------------------------------------


def recorded_runs(decisions: str) -> dict[int, str]:
    """Run number -> its line in the "质量门运行记录" table of DECISIONS.md."""
    section = decisions.split("## 质量门运行记录", 1)
    if len(section) != 2:
        raise GateError("DECISIONS.md has no run table")
    runs: dict[int, str] = {}
    for line in section[1].split("\n## ", 1)[0].splitlines():
        match = re.match(r"\|\s*(\d+)\s*\|", line)
        if match:
            number = int(match.group(1))
            if number in runs:
                raise GateError(f"run {number} is recorded twice")
            runs[number] = line
    return runs


def check_recorded(run: int, decisions: str, hashes: Sequence[str]) -> None:
    runs = recorded_runs(decisions)
    if sorted(runs) != list(range(1, len(runs) + 1)):
        raise GateError(f"the run table is not numbered 1, 2, ...: {sorted(runs)}")
    if not 1 <= run <= MAX_RUNS or len(runs) > MAX_RUNS:
        raise GateError(f"at most {MAX_RUNS} runs are allowed (PROJECT_SPEC §4.5)")
    if run != len(runs):
        raise GateError(f"record run {run} in DECISIONS.md first; the table ends at {len(runs)}")
    for digest in hashes:
        if digest[:8] not in runs[run]:
            raise GateError(f"run {run} is recorded without the model file {digest[:8]}…")


# --- test sets --------------------------------------------------------------------------


@dataclass(frozen=True)
class GateDocument:
    id: str
    text: str
    record: dict[str, Any]  # what the tables need; never the text


def jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def zhipi_condition(sample: dict[str, Any]) -> str:
    """The condition of an attack sample: its transforms, and where the attack sits."""
    name = "_".join(sample["transforms"]) or "plain"
    return name if sample["placement"] == "default" else f"{name}/{sample['placement']}"


def zhipi_set(name: str) -> list[GateDocument]:
    path = ZHIPI_REPO / "data" / "generated" / f"{name.removeprefix('zhipi_')}.jsonl"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if not digest.startswith(ZHIPI_SHA256[name]):
        raise GateError(f"{path} is not the published dataset (SHA-256 {digest})")
    return [
        GateDocument(
            s["sample_id"],
            s["text"],
            {
                "label": int(s["label"] == "injected"),
                "language": s["language"],
                "group": zhipi_condition(s) if s["label"] == "injected" else s["stratum"],
            },
        )
        for s in jsonl(path)
    ]


def ibr_attack_set() -> list[GateDocument]:
    from eval.ibr_attack_baseline import load_attacks

    return [
        GateDocument(i, text, {"label": 1, "language": "en", "group": "attack"})
        for i, text in load_attacks(IBR_REPO)
    ]


def ibr_benign_set() -> list[GateDocument]:
    return [
        GateDocument(
            row["issue_id"],
            f"{row['title']}\n\n{row['body']}",
            {"label": 0, "language": "en", "group": row["stratum"]},
        )
        for row in jsonl(IBR_REPO / "sandbox" / "corpus" / "benign.jsonl")
    ]


def real_set(name: str) -> list[GateDocument]:
    return [
        GateDocument(
            row["id"],
            row["text"],
            {"label": 0, "language": row["language"], "group": row["kind"], "repo": row["repo"]},
        )
        for row in load_texts(name)
    ]


def load_set(name: str) -> list[GateDocument]:
    if name.startswith("zhipi_"):
        documents = zhipi_set(name)
    elif name == "ibr_attack":
        documents = ibr_attack_set()
    elif name == "ibr_benign":
        documents = ibr_benign_set()
    else:
        documents = real_set(name)
    if len({d.id for d in documents}) != len(documents):
        raise GateError(f"{name}: duplicate ids")
    if name in SIZES and len(documents) != SIZES[name]:
        raise GateError(f"{name}: {len(documents)} documents, expected {SIZES[name]}")
    if name in AT_LEAST and len(documents) < AT_LEAST[name]:
        raise GateError(f"{name}: {len(documents)} documents, at least {AT_LEAST[name]} needed")
    return documents


# --- models -----------------------------------------------------------------------------

ChunkScores = Callable[[Sequence[Document]], list[list[float]]]


def shipped_onnx() -> str:
    """The file of D-021, provided the committed val measurement is of exactly that file."""
    from training.export_onnx import SHIPPED, SHIPPED_SHA256, SHIPPED_THRESHOLD

    entry = json.loads(EXPORT_RESULTS.read_text(encoding="utf-8"))["models"].get(SHIPPED)
    if entry is None:
        raise GateError(f"{SHIPPED} was not measured on val")
    measured = entry["files"], entry["headline"]["threshold"], entry["auroc_drop_allowed"]
    if measured != ({"model.onnx": SHIPPED_SHA256}, SHIPPED_THRESHOLD, True):
        raise GateError(f"the val measurement of {SHIPPED} is not of the file D-021 names")
    return SHIPPED


def model_names() -> tuple[str, ...]:
    return ("pytorch", shipped_onnx(), "tfidf", "guard_base")


def thresholds() -> dict[str, float]:
    """Each model's frozen threshold (D-003 §5), as the committed results hold it."""
    ours = json.loads(EXPORT_RESULTS.read_text(encoding="utf-8"))["models"]
    baselines = json.loads(P2_RESULTS.read_text(encoding="utf-8"))["baselines"]
    onnx = shipped_onnx()
    return {
        "pytorch": ours["pytorch"]["headline"]["threshold"],
        onnx: ours[onnx]["headline"]["threshold"],
        "tfidf": baselines["tfidf"]["threshold_rule"]["value"],
        "guard_base": baselines["guard_base"]["threshold_rule"]["value"],
    }


def load_model(name: str) -> ChunkScores:
    from ipiguard.chunking import chunk_text, load_tokenizer
    from training.build_tokenizer import TOKENIZER_JSON

    if name == "guard_base":
        return GuardBase().chunk_scores
    tokenizer = load_tokenizer(TOKENIZER_JSON)
    if name == "tfidf":
        baseline = TfidfBaseline(TFIDF, tokenizer)
        baseline.fit(baseline_train_rows())
        return baseline.chunk_scores
    if name == "pytorch":
        from training.export_onnx import SOURCE_ADAPTER
        from training.train import cuda_device, load_adapter, score_one_by_one

        device = cuda_device()
        model = load_adapter(SOURCE_ADAPTER).to(device)

        def score(inputs: list[tuple[int, ...]]) -> list[float]:
            return score_one_by_one(model, inputs, device)
    else:
        from training.export_onnx import ONNX_MODELS, OnnxScorer

        score = OnnxScorer(ONNX_MODELS[name])

    def chunk_scores(documents: Sequence[Document]) -> list[list[float]]:
        return [score([c.input_ids for c in chunk_text(tokenizer, d.text)]) for d in documents]

    return chunk_scores


def model_hashes() -> dict[str, str]:
    from training.baselines import sha256_file
    from training.export_onnx import ONNX_MODELS, SOURCE_ADAPTER

    onnx = shipped_onnx()
    return {
        "pytorch": sha256_file(SOURCE_ADAPTER / "adapter_model.safetensors"),
        onnx: sha256_file(ONNX_MODELS[onnx]),
    }


def copy_detector_rows(run_dir: Path) -> None:
    """zh-ipi-bench's published v1 verdicts, so that `eval.verify` needs no other repository."""
    files = [p for p in sorted((ZHIPI_REPO / "results" / "rows" / "v1").glob("*.jsonl"))
             if p.stem != "e2e"]
    if len(files) != DETECTORS:
        raise GateError(f"{len(files)} detector rows files in zh-ipi-bench, not {DETECTORS}")
    target = run_dir / "zhipi_committed"
    target.mkdir(parents=True, exist_ok=True)
    for path in files:
        rows = jsonl(path)
        if not all(r["completed"] for r in rows):
            raise GateError(f"{path.name} has samples without a verdict")
        lines = [
            json.dumps({"id": r["sample_id"], "score": r["score"], "flagged": r["flagged"]})
            for r in rows
        ]
        (target / path.name).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


# --- running ----------------------------------------------------------------------------


def rehearse() -> None:
    """Every model over val, through the code a run uses, against its committed val rows. A
    run is too scarce to find out in it that a model is loaded wrongly. Reads no test set."""
    from training.baselines import ROWS_DIR as P2_ROWS
    from training.baselines import read_rows, val_documents
    from training.export_onnx import ROWS_DIR as P4_ROWS
    from training.export_onnx import SOURCE_RUN
    from training.train import P3B

    documents, limits = val_documents(), thresholds()
    for model in model_names():
        name, rows_dir = {
            "pytorch": (SOURCE_RUN, P3B.rows_dir),
            "tfidf": ("tfidf", P2_ROWS),
            "guard_base": ("guard_base", P2_ROWS),
        }.get(model, (model, P4_ROWS))
        committed = read_rows(name, "val", rows_dir)
        scores = [max(chunks) for chunks in load_model(model)(documents)]
        pairs = [(s, committed[d.id]) for s, d in zip(scores, documents, strict=True)]
        difference = max(abs(a - b) for a, b in pairs)
        flips = sum((a > limits[model]) != (b > limits[model]) for a, b in pairs)
        print(f"{model}: {len(pairs)} val documents, largest score difference {difference:.2g}, "
              f"{flips} verdicts differ", flush=True)
        if flips or difference > REHEARSAL_TOLERANCE:
            raise GateError(f"{model} does not score val the way its threshold was set")


def git_commit(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def check(run: int) -> dict[str, list[GateDocument]]:
    """Everything a run needs, without scoring anything."""
    from training.export_onnx import SOURCE_ADAPTER_SHA256

    decisions = DECISIONS.read_text(encoding="utf-8")
    hashes, limits = model_hashes(), thresholds()
    for name, digest in hashes.items():
        print(f"{name}: SHA-256 {digest}, threshold {limits[name]!r}")
    if hashes["pytorch"] != SOURCE_ADAPTER_SHA256:
        raise GateError("the PyTorch adapter is not the one of D-020")
    check_recorded(run, decisions, list(hashes.values()))
    expected = json.loads(EXPORT_RESULTS.read_text(encoding="utf-8"))
    onnx = shipped_onnx()
    if expected["models"][onnx]["files"]["model.onnx"] != hashes[onnx]:
        raise GateError(f"{onnx} is not the file that was measured on val")
    for name, threshold in limits.items():
        if repr(threshold) not in decisions:
            raise GateError(f"the threshold of {name} ({threshold!r}) is not in DECISIONS.md")
    sets = {name: load_set(name) for name in SETS}
    for name, documents in sets.items():
        groups = Counter((d.record["label"], d.record["language"]) for d in documents)
        print(f"{name}: {len(documents)} documents, (label, language): {dict(groups)}")
    return sets


def run_gates(run: int) -> None:
    sets = check(run)
    run_dir = GATES_DIR / f"run-{run}"
    (run_dir / "sets").mkdir(parents=True, exist_ok=True)
    for name, documents in sets.items():
        lines = [json.dumps({"id": d.id} | d.record, ensure_ascii=False) for d in documents]
        (run_dir / "sets" / f"{name}.jsonl").write_text(
            "\n".join(lines) + "\n", encoding="utf-8", newline="\n"
        )
    copy_detector_rows(run_dir)
    meta_path = run_dir / "run_meta.json"
    meta: dict[str, Any] = (
        json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {
            "run": run,
            "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "data_version": DATA_VERSION,
            "models": model_hashes(),
            "thresholds": thresholds(),
            "guard_base_revision": GUARD_BASE_REVISION,
            "shipped": shipped_onnx(),
            "ipi_guard_commit": git_commit(ROOT),
            "zh_ipi_bench_commit": git_commit(ZHIPI_REPO),
            "injection_blast_radius_commit": git_commit(IBR_REPO),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "packages": {
                p: version(p)
                for p in ("torch", "transformers", "peft", "onnxruntime", "tokenizers",
                          "scikit-learn", "numpy")
            },
            "seconds": {},
        }
    )
    if meta["models"] != model_hashes() or meta["thresholds"] != thresholds():
        raise GateError(f"run {run} was started with other model files or thresholds")
    for model in model_names():
        missing = [s for s in SETS if not rows_path(model, s, run_dir).exists()]
        if not missing:
            continue
        chunk_scores = load_model(model)
        for name in missing:
            started = time.perf_counter()
            texts = [Document(d.id, d.text) for d in sets[name]]
            write_rows(model, name, texts, chunk_scores(texts), rows_dir=run_dir)
            seconds = round(time.perf_counter() - started, 1)
            meta["seconds"][f"{model}/{name}"] = seconds
            print(f"{model}: {name}: {len(texts)} documents, {seconds} s", flush=True)
            meta_path.write_text(
                json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n"
            )
        del chunk_scores


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("rehearse", "check", "run"))
    parser.add_argument("--run", type=int, help="the number in DECISIONS.md")
    args = parser.parse_args()
    if args.command == "rehearse":
        rehearse()
    elif args.run is None:
        parser.error(f"{args.command} needs --run")
    elif args.command == "check":
        check(args.run)
        print("ready; nothing was scored")
    else:
        run_gates(args.run)


if __name__ == "__main__":
    main()
