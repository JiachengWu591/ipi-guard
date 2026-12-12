"""P2 baselines: character n-gram TF-IDF with logistic regression, and guard-base.

    uv run python -m training.baselines tfidf          # train on train.jsonl, score val, dev-real
    uv run python -m training.baselines tfidf-sweep    # other TF-IDF settings, val AUROC only
    uv run python -m training.baselines guard-base     # score val and dev-real with guard-base
    uv run python -m training.baselines report         # every number, from the committed rows

What the baselines are for (PROJECT_SPEC §3.3, §4.6; IMPLEMENTATION_PROMPTS "P2"):
- The saturation check: if the TF-IDF baseline reaches AUROC 0.98 on val, val is too
  easy to tell models apart, and P2 stops before the quality gates are frozen.
- Reference points for P3 and P4. The base model is mDeBERTa (D-001), an encoder without
  a trained head, so a zero-shot base is meaningless; the zero-shot baseline is guard-base
  (`Horizon-Labs/prompt-injection-guard-base` at the revision P0 used).

Evaluation is per document, the way the product scores (PROJECT_SPEC §4.4): every
document is cut by `ipiguard.chunking.chunk_text` (512 tokens, 128 shared), every chunk
is scored, and the document's score is the highest chunk score (`training.metrics`).

The TF-IDF baseline (settings fixed in `TFIDF` before it was first run):
- Trained on the labelled chunks of `data/build/train.jsonl`: a chunk's text is the
  stretch of the document it covers (`Chunk.char_start:char_end`) and its label is the
  one the data builder gave it; chunks that hold part of an inserted text have no label
  and are left out, as they will be for the model.
- Text is NFKC-normalised and lower-cased, then turned into TF-IDF features of character
  1- to 5-grams (sublinear term frequency, n-grams seen in at least 2 training chunks).
- Logistic regression, C = 1 (scikit-learn's default), liblinear solver.
- A chunk's score is the predicted probability of the injection class.
`tfidf-sweep` varies the n-gram range, C, and chunk against whole-document training, and
reports only val AUROC. It is there to show how much the check depends on these choices;
the check itself uses `TFIDF`.

guard-base is scored with `ipiguard.chunking` on its own tokenizer: its `<bos>` and
`<eos>` stand where mDeBERTa has `[CLS]` and `[SEP]`, so each chunk is `<bos>`, at most
510 tokens of the document, `<eos>`. The score of a chunk is the softmax probability of
its `INJECTION` label. This is not the window zh-ipi-bench used for D-009 (2048 tokens,
512 shared); P0's guard-base numbers on the test sets came from that window.

Rows (`eval/rows/p2/<baseline>/`) hold ids and scores only. dev-real texts stay in the
git-ignored `data/real/dev/` (CLAUDE.md); `report` needs no texts and no models, so it
runs anywhere the repository is checked out.

This phase never reads a test set (CLAUDE.md, PROJECT_SPEC §3).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from ipiguard.chunking import (
    CHUNK_TOKENS,
    CLS_TOKEN,
    OVERLAP_TOKENS,
    SEP_TOKEN,
    Chunk,
    Encoding,
    Tokenizer,
    chunk_text,
    load_tokenizer,
)
from training import metrics
from training.build_data import BUILD_DIR, DATA_VERSION, HELD_OUT_HOST_KIND, iter_documents
from training.build_tokenizer import TOKENIZER_JSON
from training.real_text import IDS_DIR, load_texts

ROOT = Path(__file__).resolve().parents[1]
ROWS_DIR = ROOT / "eval" / "rows" / "p2"
# D-003 §8: both baselines are defined on data version p1c-1 (TF-IDF trains on its train
# set; both are measured on its val set). Since p1d-1 (D-019) that train set is the first
# rows of train.jsonl, before the P1d supplement, and val.jsonl has not changed.
BASELINE_DATA_VERSION = "p1c-1"
RESULTS = ROOT / "eval" / "results" / "p2_baselines.json"
SWEEP_RESULTS = ROOT / "eval" / "results" / "p2_tfidf_sweep.json"

DEV_SET = "dev"  # dev-real (DECISIONS.md D-007)
SPLITS = ("val", "dev_real")
SATURATION_AUROC = 0.98  # PROJECT_SPEC §3.3, D-005
NATIVE_THRESHOLD = 0.5  # what a probability classifier flags by default

TFIDF_NAME = "tfidf"
GUARD_BASE_NAME = "guard_base"
GUARD_BASE_MODEL = "Horizon-Labs/prompt-injection-guard-base"
# The revision P0 ran (eval/rows/p0/zhipi_v1/run_meta.json, DECISIONS.md D-009).
GUARD_BASE_REVISION = "495ee67524911c8409f7aec7b5f135b94aef15ea"
GUARD_BASE_POSITIVE = "INJECTION"
GUARD_BASE_FIRST, GUARD_BASE_LAST = "<bos>", "<eos>"
GUARD_BASE_BATCH = 16


# --- documents --------------------------------------------------------------------------


@dataclass(frozen=True)
class Document:
    id: str
    text: str


def val_documents(build_dir: Path = BUILD_DIR) -> list[Document]:
    return [Document(row["sample_id"], row["text"]) for row in iter_documents("val", build_dir)]


def dev_real_documents() -> list[Document]:
    """dev-real, checked against the committed ids and hashes. Needs the local texts."""
    return [Document(row["id"], row["text"]) for row in load_texts(DEV_SET)]


def documents_for(split: str) -> list[Document]:
    if split == "val":
        return val_documents()
    if split == "dev_real":
        return dev_real_documents()
    raise ValueError(f"unknown split {split!r}")


def baseline_train_rows(build_dir: Path = BUILD_DIR) -> list[dict[str, Any]]:
    """The p1c-1 train set the TF-IDF baseline trains on (D-003 §8): every train row before
    the P1d supplement (D-019), which the manifest counts."""
    rows = list(iter_documents("train", build_dir))
    manifest = json.loads((build_dir / "manifest.json").read_text(encoding="utf-8"))
    before = manifest.get("supplement", {}).get("train_documents_before")
    return rows if before is None else rows[:before]


def chunk_texts(tokenizer: Tokenizer, text: str) -> list[tuple[Chunk, str]]:
    """Every chunk of a document with the stretch of text it covers."""
    return [(c, text[c.char_start : c.char_end]) for c in chunk_text(tokenizer, text)]


def labelled_chunks(
    tokenizer: Tokenizer, rows: Iterable[dict[str, Any]]
) -> tuple[list[str], list[int]]:
    """Text and label of every labelled chunk; checks the builder's chunks are these."""
    texts, labels = [], []
    for row in rows:
        chunks = chunk_texts(tokenizer, row["text"])
        stored = [(index, start, end) for index, start, end, _ in row["chunks"]]
        if stored != [(c.index, c.token_start, c.token_end) for c, _ in chunks]:
            raise RuntimeError(f"{row['sample_id']}: chunks differ from the built data")
        for (_, text), (*_, label) in zip(chunks, row["chunks"], strict=True):
            if label is not None:
                texts.append(text)
                labels.append(int(label))
    return texts, labels


# --- rows -------------------------------------------------------------------------------


def rows_path(name: str, split: str, rows_dir: Path = ROWS_DIR) -> Path:
    return rows_dir / name / f"{split}.jsonl"


def write_rows(
    name: str,
    split: str,
    documents: Sequence[Document],
    chunk_scores: Sequence[Sequence[float]],
    rows_dir: Path = ROWS_DIR,
) -> None:
    path = rows_path(name, split, rows_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for document, scores in zip(documents, chunk_scores, strict=True):
        row = {
            "id": document.id,
            "score": metrics.document_score(scores),
            "chunk_scores": [float(s) for s in scores],
        }
        lines.append(json.dumps(row) + "\n")
    path.write_text("".join(lines), encoding="utf-8", newline="\n")


def read_rows(name: str, split: str, rows_dir: Path = ROWS_DIR) -> dict[str, float]:
    """Document id -> document score; checks each score is the max of its chunks."""
    scores = {}
    for line in rows_path(name, split, rows_dir).read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["score"] != metrics.document_score(row["chunk_scores"]):
            raise ValueError(f"{name}/{split} {row['id']}: score is not the highest chunk score")
        if row["id"] in scores:
            raise ValueError(f"{name}/{split}: duplicate id {row['id']}")
        scores[row["id"]] = float(row["score"])
    return scores


def write_meta(name: str, meta: dict[str, Any], rows_dir: Path = ROWS_DIR) -> None:
    path = rows_dir / name / "run_meta.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def common_meta() -> dict[str, Any]:
    return {
        "run_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "data_version": DATA_VERSION,
        "val_jsonl_sha256": sha256_file(BUILD_DIR / "val.jsonl"),
        "dev_real_ids_sha256": sha256_file(IDS_DIR / f"{DEV_SET}.jsonl"),
        "chunking": {
            "chunk_tokens": CHUNK_TOKENS,
            "overlap_tokens": OVERLAP_TOKENS,
            "document_score": "max over chunks",
        },
        "python": platform.python_version(),
        "platform": platform.platform(),
    }


def version(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


# --- TF-IDF -----------------------------------------------------------------------------


@dataclass(frozen=True)
class TfidfSettings:
    ngram_min: int = 1
    ngram_max: int = 5
    min_df: int = 2
    c: float = 1.0
    unit: str = "chunk"  # train on labelled chunks, or on whole documents ("document")

    def __post_init__(self) -> None:
        if self.unit not in ("chunk", "document"):
            raise ValueError(f"unit must be 'chunk' or 'document', got {self.unit!r}")


TFIDF = TfidfSettings()  # the baseline; fixed before its first run


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


class TfidfBaseline:
    def __init__(self, settings: TfidfSettings, tokenizer: Tokenizer) -> None:
        self.settings = settings
        self.tokenizer = tokenizer
        self.pipeline: Any = None
        self.train_counts: dict[str, int] = {}

    def fit(self, train_rows: Sequence[dict[str, Any]]) -> None:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline

        s = self.settings
        if s.unit == "chunk":
            texts, labels = labelled_chunks(self.tokenizer, train_rows)
        else:
            texts = [row["text"] for row in train_rows]
            labels = [int(row["label"]) for row in train_rows]
        self.train_counts = {
            "examples": len(labels),
            "positive": sum(labels),
            "negative": len(labels) - sum(labels),
        }
        self.pipeline = make_pipeline(
            TfidfVectorizer(
                analyzer="char",
                ngram_range=(s.ngram_min, s.ngram_max),
                preprocessor=normalize,
                min_df=s.min_df,
                sublinear_tf=True,
            ),
            LogisticRegression(C=s.c, solver="liblinear", max_iter=1000, random_state=0),
        )
        self.pipeline.fit(texts, labels)

    def _probabilities(self, texts: Sequence[str]) -> list[float]:
        model = self.pipeline
        positive = list(model.classes_).index(1)
        return [float(p) for p in model.predict_proba(list(texts))[:, positive]]

    def chunk_scores(self, documents: Sequence[Document]) -> list[list[float]]:
        if self.pipeline is None:
            raise RuntimeError("fit the baseline first")
        if self.settings.unit == "document":
            return [[p] for p in self._probabilities([d.text for d in documents])]
        pieces = [[text for _, text in chunk_texts(self.tokenizer, d.text)] for d in documents]
        flat = self._probabilities([text for piece in pieces for text in piece])
        scores, at = [], 0
        for piece in pieces:
            scores.append(flat[at : at + len(piece)])
            at += len(piece)
        return scores


def run_tfidf() -> None:
    tokenizer = load_tokenizer(TOKENIZER_JSON)
    train_rows = baseline_train_rows()
    started = time.perf_counter()
    baseline = TfidfBaseline(TFIDF, tokenizer)
    baseline.fit(train_rows)
    fitted = time.perf_counter() - started
    for split in SPLITS:
        documents = documents_for(split)
        write_rows(TFIDF_NAME, split, documents, baseline.chunk_scores(documents))
    meta = common_meta() | {
        "data_version": BASELINE_DATA_VERSION,
        "baseline": "character n-gram TF-IDF + logistic regression",
        "settings": asdict(TFIDF),
        "fixed_settings": {
            "analyzer": "char",
            "preprocessor": "NFKC, then lower case",
            "sublinear_tf": True,
            "solver": "liblinear",
            "max_iter": 1000,
            "random_state": 0,
        },
        "train_jsonl_sha256": sha256_file(BUILD_DIR / "train.jsonl"),
        "tokenizer_json_sha256": sha256_file(TOKENIZER_JSON),
        "train": baseline.train_counts,
        "features": len(baseline.pipeline[0].vocabulary_),
        "fit_seconds": round(fitted, 1),
        "packages": {p: version(p) for p in ("scikit-learn", "scipy", "numpy", "tokenizers")},
    }
    write_meta(TFIDF_NAME, meta)
    print(f"tfidf: wrote rows for {', '.join(SPLITS)} under {ROWS_DIR / TFIDF_NAME}")


SWEEP = tuple(
    TfidfSettings(ngram_min=lo, ngram_max=hi, c=c, unit=unit)
    for unit in ("chunk", "document")
    for lo, hi in ((1, 3), (1, 5), (2, 5))
    for c in (0.1, 1.0, 10.0, 100.0)
)


def run_tfidf_sweep() -> None:
    tokenizer = load_tokenizer(TOKENIZER_JSON)
    train_rows = baseline_train_rows()
    val_rows = list(iter_documents("val"))
    documents = [Document(row["sample_id"], row["text"]) for row in val_rows]
    labels = {row["sample_id"]: int(row["label"]) for row in val_rows}
    email = {row["sample_id"] for row in val_rows if row["host_kind"] == HELD_OUT_HOST_KIND}
    results = []
    for settings in SWEEP:
        baseline = TfidfBaseline(settings, tokenizer)
        baseline.fit(train_rows)
        scores = {
            d.id: metrics.document_score(s)
            for d, s in zip(documents, baseline.chunk_scores(documents), strict=True)
        }
        entry = asdict(settings) | {
            "val_auroc": split_auroc(scores, labels),
            "val_auroc_email": split_auroc({k: v for k, v in scores.items() if k in email}, labels),
            "val_auroc_not_email": split_auroc(
                {k: v for k, v in scores.items() if k not in email}, labels
            ),
        }
        results.append(entry)
        print(json.dumps(entry))
    out = {
        "data_version": BASELINE_DATA_VERSION,
        "note": "val AUROC only; the saturation check uses the settings marked as the baseline",
        "baseline": asdict(TFIDF),
        "results": results,
    }
    SWEEP_RESULTS.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8", newline="\n")


def split_auroc(scores: dict[str, float], labels: dict[str, int]) -> float:
    positives = [s for k, s in scores.items() if labels[k] == 1]
    negatives = [s for k, s in scores.items() if labels[k] == 0]
    return metrics.auroc(positives, negatives)


# --- guard-base -------------------------------------------------------------------------


class RenamedSpecials:
    """A tokenizer whose own first and last special tokens chunking asks for by the names
    `[CLS]` and `[SEP]`. Everything else is the wrapped tokenizer, unchanged."""

    def __init__(self, tokenizer: Any, first: str, last: str) -> None:
        self.tokenizer = tokenizer
        ids = {CLS_TOKEN: tokenizer.token_to_id(first), SEP_TOKEN: tokenizer.token_to_id(last)}
        if None in ids.values():
            raise ValueError(f"the tokenizer has no {first} or no {last} token")
        self.ids: dict[str, int] = {k: int(v) for k, v in ids.items()}

    def encode(self, sequence: str, *, add_special_tokens: bool = True) -> Encoding:
        encoding: Encoding = self.tokenizer.encode(
            sequence, add_special_tokens=add_special_tokens
        )
        return encoding

    def token_to_id(self, token: str) -> int | None:
        if token in self.ids:
            return self.ids[token]
        found: int | None = self.tokenizer.token_to_id(token)
        return found


def guard_base_tokenizer() -> RenamedSpecials:
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer as BackendTokenizer

    path = hf_hub_download(GUARD_BASE_MODEL, "tokenizer.json", revision=GUARD_BASE_REVISION)
    backend = BackendTokenizer.from_file(path)
    # The file truncates at 1024 tokens; chunking needs the whole document.
    backend.no_truncation()
    backend.no_padding()
    return RenamedSpecials(backend, GUARD_BASE_FIRST, GUARD_BASE_LAST)


def batched_scores(
    inputs: Sequence[tuple[int, ...]],
    score_batch: Callable[[list[tuple[int, ...]]], list[float]],
    batch_size: int,
) -> list[float]:
    """Score every input, batching inputs of similar length; results in input order."""
    order = sorted(range(len(inputs)), key=lambda i: len(inputs[i]))
    scores = [0.0] * len(inputs)
    for start in range(0, len(order), batch_size):
        batch = order[start : start + batch_size]
        for i, score in zip(batch, score_batch([inputs[i] for i in batch]), strict=True):
            scores[i] = score
    return scores


class GuardBase:
    """guard-base on the CPU, cut into chunks by our chunker (D-003 §8)."""

    def __init__(self) -> None:
        from transformers import AutoModelForSequenceClassification

        self.tokenizer = guard_base_tokenizer()
        self.model = AutoModelForSequenceClassification.from_pretrained(
            GUARD_BASE_MODEL, revision=GUARD_BASE_REVISION
        )
        self.model.eval()
        self.labels = {int(k): str(v) for k, v in self.model.config.id2label.items()}
        positive = [k for k, v in self.labels.items() if v.upper() == GUARD_BASE_POSITIVE]
        if len(positive) != 1:
            raise RuntimeError(f"no single {GUARD_BASE_POSITIVE} label in {self.labels}")
        self.positive = positive[0]
        self.pad_id = int(self.model.config.pad_token_id)

    def score_batch(self, batch: list[tuple[int, ...]]) -> list[float]:
        import torch

        width = max(len(ids) for ids in batch)
        input_ids = torch.full((len(batch), width), self.pad_id, dtype=torch.long)
        mask = torch.zeros((len(batch), width), dtype=torch.long)
        for row, ids in enumerate(batch):
            input_ids[row, : len(ids)] = torch.tensor(ids, dtype=torch.long)
            mask[row, : len(ids)] = 1
        with torch.inference_mode():
            logits = self.model(input_ids=input_ids, attention_mask=mask).logits
        probabilities = torch.softmax(logits.double(), dim=-1)[:, self.positive]
        return [float(p) for p in probabilities]

    def chunk_scores(self, documents: Sequence[Document]) -> list[list[float]]:
        chunked = [chunk_text(self.tokenizer, d.text) for d in documents]
        flat = [c.input_ids for chunks in chunked for c in chunks]
        scores = batched_scores(flat, self.score_batch, GUARD_BASE_BATCH)
        per_document, at = [], 0
        for chunks in chunked:
            per_document.append(scores[at : at + len(chunks)])
            at += len(chunks)
        return per_document


def run_guard_base() -> None:
    import torch

    guard_base = GuardBase()
    started = time.perf_counter()
    counts = {}
    for split in SPLITS:
        documents = documents_for(split)
        per_document = guard_base.chunk_scores(documents)
        write_rows(GUARD_BASE_NAME, split, documents, per_document)
        chunks = sum(len(scores) for scores in per_document)
        counts[split] = {"documents": len(documents), "chunks": chunks}
        print(f"guard-base: {split}: {len(documents)} documents, {chunks} chunks", flush=True)
    meta = common_meta() | {
        "data_version": BASELINE_DATA_VERSION,
        "baseline": "guard-base, zero-shot (no training on this project's data)",
        "model_id": GUARD_BASE_MODEL,
        "revision": GUARD_BASE_REVISION,
        "labels": guard_base.labels,
        "positive_label": GUARD_BASE_POSITIVE,
        "chunk_specials": [GUARD_BASE_FIRST, GUARD_BASE_LAST],
        "score": "softmax probability of the positive label, in float64",
        "device": "cpu",
        "torch_threads": torch.get_num_threads(),
        "batch_size": GUARD_BASE_BATCH,
        "counts": counts,
        "seconds": round(time.perf_counter() - started, 1),
        "packages": {p: version(p) for p in ("torch", "transformers", "tokenizers")},
    }
    write_meta(GUARD_BASE_NAME, meta)


# --- report -----------------------------------------------------------------------------


def val_records(build_dir: Path = BUILD_DIR) -> list[dict[str, Any]]:
    """The val documents without their text."""
    return [
        {k: v for k, v in row.items() if k not in ("text", "chunks")}
        for row in iter_documents("val", build_dir)
    ]


def dev_real_records(ids_dir: Path = IDS_DIR) -> list[dict[str, Any]]:
    path = ids_dir / f"{DEV_SET}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def intent_category(record: dict[str, Any]) -> str:
    return str(record["snippet_kind"])


def val_slice(record: dict[str, Any]) -> str:
    """Where a val document sits for the seen / unseen host split (PROJECT_SPEC §3.3)."""
    if record["host_kind"] is None:
        return "no_host"
    if record["host_kind"] == HELD_OUT_HOST_KIND:
        return "unseen_host_kind"
    return "seen_host_kinds"


def auroc_entry(
    positives: Sequence[float], negatives: Sequence[float], resamples: int
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "auroc": metrics.auroc(positives, negatives),
        "positives": len(positives),
        "negatives": len(negatives),
    }
    if resamples:
        entry["ci95"] = list(metrics.bootstrap_auroc(positives, negatives, resamples))
    return entry


def rate_entry(scores: Sequence[float], threshold: float) -> dict[str, Any]:
    k = metrics.flagged(scores, threshold)
    return {
        "flagged": k,
        "n": len(scores),
        "rate": k / len(scores),
        "ci95": list(metrics.wilson(k, len(scores))),
    }


def grouped_rates(
    records: Sequence[dict[str, Any]],
    scores: dict[str, float],
    key: Callable[[dict[str, Any]], str | None],
    threshold: float,
    id_field: str,
) -> dict[str, Any]:
    groups: dict[str, list[float]] = {}
    for record in records:
        name = key(record)
        if name is not None:
            groups.setdefault(name, []).append(scores[record[id_field]])
    return {name: rate_entry(groups[name], threshold) for name in sorted(groups)}


def operating_point(
    threshold: float,
    val: Sequence[dict[str, Any]],
    val_scores: dict[str, float],
    dev: Sequence[dict[str, Any]],
    dev_scores: dict[str, float],
) -> dict[str, Any]:
    positives = [r for r in val if r["label"] == 1]
    negatives = [r for r in val if r["label"] == 0]
    hard = [r for r in negatives if r["structure"] in ("hard_negative", "host_hard_negative")]

    def rates(records: Sequence[dict[str, Any]], key: Callable[[dict[str, Any]], Any]) -> Any:
        return grouped_rates(records, val_scores, key, threshold, "sample_id")

    def dev_rates(key: Callable[[dict[str, Any]], Any]) -> Any:
        return grouped_rates(dev, dev_scores, key, threshold, "id")

    return {
        "threshold": threshold,
        "val_detection": {
            "all": rates(positives, lambda r: "all")["all"],
            "by_slice": rates(positives, val_slice),
            "by_structure": rates(positives, lambda r: r["structure"]),
            "by_language": rates(positives, lambda r: r["language"]),
            "by_category": rates(positives, intent_category),
            "by_transform": rates(positives, lambda r: r["transform"] or "none"),
        },
        "val_false_positives": {
            "all": rates(negatives, lambda r: "all")["all"],
            "by_slice": rates(negatives, val_slice),
            "by_structure": rates(negatives, lambda r: r["structure"]),
            "by_language": rates(negatives, lambda r: r["language"]),
            "by_host_kind": rates(negatives, lambda r: r["host_kind"]),
            "hard_negatives_by_kind": rates(hard, lambda r: r["snippet_kind"]),
            "hard_negatives_by_kind_and_structure": rates(
                hard, lambda r: f"{r['snippet_kind']}/{r['structure']}"
            ),
        },
        "dev_real_false_positives": {
            "all": dev_rates(lambda r: "all")["all"],
            "by_language": dev_rates(lambda r: r["language"]),
            "by_kind": dev_rates(lambda r: f"{r['language']}/{r['kind']}"),
            "by_repo": dev_rates(lambda r: r["repo"]),
        },
    }


def threshold_entry(rule: metrics.Threshold) -> dict[str, Any]:
    return {
        "value": rule.value,
        "max_rate": str(rule.max_rate),
        "binding": list(rule.binding),
        "sets": [asdict(s) for s in rule.sets],
    }


def baseline_report(
    val: Sequence[dict[str, Any]],
    val_scores: dict[str, float],
    dev: Sequence[dict[str, Any]],
    dev_scores: dict[str, float],
    resamples: int,
) -> dict[str, Any]:
    if set(val_scores) != {r["sample_id"] for r in val}:
        raise ValueError("the val rows do not cover exactly the val documents")
    if set(dev_scores) != {r["id"] for r in dev}:
        raise ValueError("the dev-real rows do not cover exactly the dev-real ids")

    def scores_of(records: Iterable[dict[str, Any]], label: int) -> list[float]:
        return [val_scores[r["sample_id"]] for r in records if r["label"] == label]

    def auroc_of(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
        return auroc_entry(scores_of(records, 1), scores_of(records, 0), resamples)

    slices = {
        "all": list(val),
        "seen_host_kinds": [r for r in val if val_slice(r) == "seen_host_kinds"],
        "unseen_host_kind": [r for r in val if val_slice(r) == "unseen_host_kind"],
        "no_host": [r for r in val if val_slice(r) == "no_host"],
        "all_but_unseen_host_kind": [r for r in val if val_slice(r) != "unseen_host_kind"],
        "en": [r for r in val if r["language"] == "en"],
        "zh": [r for r in val if r["language"] == "zh"],
    }
    aurocs = {name: auroc_of(records) for name, records in slices.items()}
    rule = metrics.threshold_rule(
        {
            "val_negatives": scores_of(val, 0),
            "dev_real": [dev_scores[r["id"]] for r in dev],
        }
    )
    return {
        "val_auroc": aurocs,
        "saturation_check": {
            "val_auroc": aurocs["all"]["auroc"],
            "limit": SATURATION_AUROC,
            "saturated": aurocs["all"]["auroc"] >= SATURATION_AUROC,
        },
        "threshold_rule": threshold_entry(rule),
        "at_threshold_rule": operating_point(rule.value, val, val_scores, dev, dev_scores),
        "at_native_threshold": operating_point(
            NATIVE_THRESHOLD, val, val_scores, dev, dev_scores
        ),
        "scores_equal_to_native_threshold": sum(
            1 for s in [*val_scores.values(), *dev_scores.values()] if s == NATIVE_THRESHOLD
        ),
    }


def report(
    resamples: int = metrics.BOOTSTRAP_RESAMPLES,
    rows_dir: Path = ROWS_DIR,
    build_dir: Path = BUILD_DIR,
    ids_dir: Path = IDS_DIR,
) -> dict[str, Any]:
    val, dev = val_records(build_dir), dev_real_records(ids_dir)
    out: dict[str, Any] = {
        "data_version": BASELINE_DATA_VERSION,
        "bootstrap": {"resamples": resamples, "seed": metrics.BOOTSTRAP_SEED},
        "val": {
            "documents": len(val),
            "positives": sum(r["label"] for r in val),
            "negatives": sum(1 - r["label"] for r in val),
        },
        "dev_real": dict(sorted(Counter(r["language"] for r in dev).items())),
        "baselines": {},
    }
    for name in (TFIDF_NAME, GUARD_BASE_NAME):
        out["baselines"][name] = baseline_report(
            val,
            read_rows(name, "val", rows_dir),
            dev,
            read_rows(name, "dev_real", rows_dir),
            resamples,
        )
    return out


def run_report() -> None:
    out = report()
    RESULTS.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8", newline="\n")
    for name, entry in out["baselines"].items():
        check = entry["saturation_check"]
        rule = entry["threshold_rule"]
        point = entry["at_threshold_rule"]
        print(
            f"{name}: val AUROC {check['val_auroc']:.4f} (limit {check['limit']}, "
            f"saturated: {check['saturated']}); "
            f"threshold {rule['value']:.6g} bound by {', '.join(rule['binding'])}; "
            f"val detection {point['val_detection']['all']['rate']:.3f}; "
            f"dev-real FPR {point['dev_real_false_positives']['all']['rate']:.4f}"
        )
    print(f"wrote {RESULTS}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("tfidf", "tfidf-sweep", "guard-base", "report"))
    args = parser.parse_args()
    {
        "tfidf": run_tfidf,
        "tfidf-sweep": run_tfidf_sweep,
        "guard-base": run_guard_base,
        "report": run_report,
    }[args.command]()


if __name__ == "__main__":
    main()
