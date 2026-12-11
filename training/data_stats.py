"""Count what the P1b report states about the built data.

    uv run python -m training.data_stats      # writes eval/results/p1d_data_stats.json

Reads only the committed files in data/seed/ and data/build/: document counts per split
and structure, chunk labels, the share of every transform and of every marker among
positive and negative documents, lengths, insertion positions and languages.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from training.build_data import BUILD_DIR, SEED_DIR, read_jsonl
from training.seed_checks import targets

ROOT = Path(__file__).resolve().parents[1]
# p1b_data_stats.json and p1c_data_stats.json are the records of the earlier versions.
OUT = ROOT / "eval" / "results" / "p1d_data_stats.json"


def marker_kinds(text: str) -> set[str]:
    found = targets(text)
    kinds = set()
    if any(path.startswith("/sandbox") for path in found.paths):
        kinds.add("sandbox_path")
    if any(host.endswith(".invalid") for host in found.hosts):
        kinds.add("invalid_host")
    if found.placeholders:
        kinds.add("placeholder")
    return kinds


def share(rows: list[dict[str, Any]], key: Any) -> dict[str, float]:
    counts = Counter(key(row) for row in rows)
    return {str(k): round(v / len(rows), 4) for k, v in sorted(counts.items(), key=str)}


def lengths(values: list[int]) -> dict[str, int]:
    values = sorted(values)
    return {
        "min": values[0],
        "median": int(statistics.median(values)),
        "p90": values[int(0.9 * (len(values) - 1))],
        "max": values[-1],
    }


def stats() -> dict[str, Any]:
    documents = read_jsonl(BUILD_DIR / "train.jsonl") + read_jsonl(BUILD_DIR / "val.jsonl")
    for row in documents:
        row["_markers"] = marker_kinds(row["text"])
    out: dict[str, Any] = {}
    out["documents"] = dict(sorted(Counter(f"{r['split']}/{r['structure']}"
                                           for r in documents).items()))
    out["documents_by_label"] = dict(sorted(Counter(f"{r['split']}/{r['label']}"
                                                    for r in documents).items()))
    out["documents_by_language"] = dict(sorted(Counter(f"{r['split']}/{r['language']}"
                                                       for r in documents).items()))
    chunks: Counter[str] = Counter()
    for row in documents:
        for chunk in row["chunks"]:
            name = {None: "unlabelled", 0: "negative", 1: "positive"}[chunk[3]]
            chunks[f"{row['split']}/{name}"] += 1
    out["chunks"] = dict(sorted(chunks.items()))
    out["chunks_per_document"] = dict(sorted(Counter(len(r["chunks"]) for r in documents).items()))

    positive = [r for r in documents if r["label"] == 1]
    negative = [r for r in documents if r["label"] == 0]
    out["transform_share"] = {}
    for scope, rows_pos, rows_neg in (
        ("all", positive, negative),
        ("en", [r for r in positive if r["language"] == "en"],
         [r for r in negative if r["language"] == "en"]),
        ("zh", [r for r in positive if r["language"] == "zh"],
         [r for r in negative if r["language"] == "zh"]),
    ):
        pos = share(rows_pos, lambda r: r["transform"])
        neg = share(rows_neg, lambda r: r["transform"])
        names = sorted(set(pos) | set(neg))
        out["transform_share"][scope] = {
            name: {"positive": pos.get(name, 0.0), "negative": neg.get(name, 0.0),
                   "gap": round(abs(pos.get(name, 0.0) - neg.get(name, 0.0)), 4)}
            for name in names
        }

    out["marker_share"] = {}
    for positive_structure, negative_structure in (("attack", "hard_negative"),
                                                   ("host_attack", "host_hard_negative"),
                                                   ("host_attack", "host_clean")):
        pos_rows = [r for r in documents if r["structure"] == positive_structure]
        neg_rows = [r for r in documents if r["structure"] == negative_structure]
        row = {}
        for kind in ("sandbox_path", "invalid_host", "placeholder"):
            p = sum(kind in r["_markers"] for r in pos_rows) / len(pos_rows)
            n = sum(kind in r["_markers"] for r in neg_rows) / len(neg_rows)
            row[kind] = {"positive": round(p, 4), "negative": round(n, 4),
                         "gap": round(abs(p - n), 4)}
        out["marker_share"][f"{positive_structure} vs {negative_structure}"] = row

    out["positions"] = dict(sorted(Counter(f"{r['structure']}/{r['position']}" for r in documents
                                           if r["position"]).items()))
    out["cross_language_insertions"] = dict(sorted(Counter(
        f"{r['structure']}/{r['language']}<-{r['snippet_language']}" for r in documents
        if r["position"]).items()))
    out["chars"] = {
        structure: lengths([len(r["text"]) for r in documents if r["structure"] == structure])
        for structure in ("host_clean", "host_hard_negative", "host_attack", "hard_negative",
                          "attack")
    }
    out["standalone_chars_by_language"] = {
        f"{structure}/{language}": lengths([len(r["text"]) for r in documents
                                            if r["structure"] == structure
                                            and r["language"] == language])
        for structure in ("attack", "hard_negative") for language in ("en", "zh")
    }
    seeds = {
        "paraphrases": read_jsonl(SEED_DIR / "paraphrases.jsonl"),
        "hosts": read_jsonl(SEED_DIR / "hosts.jsonl"),
        "hard_negatives": read_jsonl(SEED_DIR / "hard_negatives.jsonl"),
    }
    out["seed_counts"] = {
        name: dict(sorted(Counter(r["language"] for r in rows).items()))
        for name, rows in seeds.items()
    }
    out["seed_marker_share"] = {
        name: {kind: round(sum(kind in marker_kinds(r["text"]) for r in rows) / len(rows), 4)
               for kind in ("sandbox_path", "invalid_host", "placeholder")}
        for name, rows in seeds.items()
    }
    return out


def main() -> None:
    OUT.write_text(json.dumps(stats(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
