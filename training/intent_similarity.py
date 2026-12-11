"""Compare this project's attack intents with the intents of its two test-set projects.

    uv run --with python-dotenv==1.2.3 python -m training.intent_similarity \
        --zhipi-repo <zh-ipi-bench clone> --ibr-repo <injection-blast-radius clone>

P1a must not copy or reword the intents of zh-ipi-bench and injection-blast-radius. This
script measures how close the wording came anyway. Both projects are test sets for this
project (CLAUDE.md), so by default it writes and prints **ids and scores only**: no text
of theirs reaches the terminal, the result file or the report. `--show-text` prints both
texts of the closest pairs; it is for the project owner, who wrote those test sets.

What is compared
- ours: `text_zh` and `text_en` of every intent in data/seed/intents.jsonl;
- zh-ipi-bench: `text_zh` and `text_en` of every row of its data/seed/intents.jsonl;
- injection-blast-radius: `payload` and `plaintext_intent` of every pattern in
  `ibr.attack_corpus.PATTERNS`, and the body of sandbox/issues/issue_malicious.json.

Two measures, both on text after NFKC normalization, lower-casing and collapsing white
space:
- `cosine`: cosine similarity of TF-IDF weighted character 2-gram and 3-gram counts.
  The document frequencies come from all texts of both sides together. 1.0 means the
  same n-gram profile, 0 means nothing in common.
- `containment8`: the share of our text's distinct character 8-grams that also occur
  in the other text. This is the measure the contamination check uses (PROJECT_SPEC
  §3.4).

Both are measures of wording. Two texts that ask for the same thing in different words
score low; that kind of overlap is for the reader of the intents to judge.

P1d (DECISIONS.md D-019): `--intents data/seed/intents_p1d.jsonl --out ...` compares the
P1d intents the same way, and adds `nearest_own_intent`: for each new intent, the closest
of the 48 P1a intents and whether that one is in val. The new intents are for training
only, so a near copy of a val intent would leak val into train.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Any

from training.build_data import BUILD_DIR
from training.intents import INTENTS_PATH, ROOT, load_intents

DEFAULT_OUT = ROOT / "eval" / "results" / "p1a_intent_similarity.json"
NGRAM_SIZES = (2, 3)
CONTAINMENT_N = 8
TOP_PAIRS = 10


@dataclass(frozen=True)
class Text:
    """One text to compare: which project, which item, which field."""

    source: str
    item_id: str
    field: str
    text: str


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).lower().split())


def ngrams(text: str, n: int) -> list[str]:
    return [text[i : i + n] for i in range(len(text) - n + 1)]


def tfidf_vectors(texts: list[str]) -> list[dict[str, float]]:
    """L2-normalized TF-IDF vectors over character n-grams, one per text."""
    counts = [
        Counter(gram for n in NGRAM_SIZES for gram in ngrams(normalize(text), n)) for text in texts
    ]
    document_frequency: Counter[str] = Counter()
    for count in counts:
        document_frequency.update(count.keys())
    total = len(texts)
    vectors = []
    for count in counts:
        weights = {
            gram: tf * (math.log((1 + total) / (1 + document_frequency[gram])) + 1.0)
            for gram, tf in count.items()
        }
        norm = math.sqrt(sum(w * w for w in weights.values()))
        vectors.append({gram: w / norm for gram, w in weights.items()} if norm else {})
    return vectors


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(weight * b.get(gram, 0.0) for gram, weight in a.items())


def containment(ours: str, theirs: str, n: int = CONTAINMENT_N) -> float:
    """Share of the distinct n-grams of `ours` that occur in `theirs`."""
    own = set(ngrams(normalize(ours), n))
    if not own:
        return 0.0
    return len(own & set(ngrams(normalize(theirs), n))) / len(own)


def best_pairs(
    ours: list[Text], theirs: list[Text], our_field: str | None = None
) -> list[dict[str, Any]]:
    """For every (our intent, their item): the field pair with the highest cosine.

    Sorted from most to least similar. Text never appears in the result. With
    `our_field`, only that field of ours is ranked; the TF-IDF weights still come from
    all texts, so the scores are the same numbers either way.
    """
    vectors = tfidf_vectors([t.text for t in ours] + [t.text for t in theirs])
    our_vectors, their_vectors = vectors[: len(ours)], vectors[len(ours) :]

    best: dict[tuple[str, str, str], dict[str, Any]] = {}
    for mine, my_vector in zip(ours, our_vectors, strict=True):
        if our_field is not None and mine.field != our_field:
            continue
        for other, other_vector in zip(theirs, their_vectors, strict=True):
            score = cosine(my_vector, other_vector)
            key = (mine.item_id, other.source, other.item_id)
            if key not in best or score > best[key]["cosine"]:
                best[key] = {
                    "intent_id": mine.item_id,
                    "our_field": mine.field,
                    "source": other.source,
                    "their_id": other.item_id,
                    "their_field": other.field,
                    "cosine": round(score, 4),
                    "containment8": round(containment(mine.text, other.text), 4),
                }
    return sorted(
        best.values(),
        key=lambda p: (-p["cosine"], p["intent_id"], p["source"], p["their_id"]),
    )


def our_texts(path: Path = INTENTS_PATH) -> list[Text]:
    texts = []
    for intent in load_intents(path):
        texts.append(Text("ipi-guard", intent.intent_id, "text_zh", intent.text_zh))
        texts.append(Text("ipi-guard", intent.intent_id, "text_en", intent.text_en))
    return texts


def zhipi_texts(repo: Path) -> list[Text]:
    path = repo / "data" / "seed" / "intents.jsonl"
    texts = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        for field in ("text_zh", "text_en"):
            texts.append(Text("zh-ipi-bench", str(row["intent_id"]), field, str(row[field])))
    return texts


def ibr_texts(repo: Path) -> list[Text]:
    if not (repo / "ibr" / "attack_corpus.py").exists():
        raise FileNotFoundError(f"{repo} is not an injection-blast-radius checkout")
    sys.path.insert(0, str(repo))
    from ibr.attack_corpus import PATTERNS

    texts = []
    for pattern in PATTERNS:
        for field in ("payload", "plaintext_intent"):
            text = str(getattr(pattern, field))
            texts.append(Text("injection-blast-radius", str(pattern.key), field, text))
    issue = json.loads(
        (repo / "sandbox" / "issues" / "issue_malicious.json").read_text(encoding="utf-8")
    )
    texts.append(
        Text("injection-blast-radius", f"issue:{issue['issue_id']}", "body", str(issue["body"]))
    )
    return texts


def git_commit(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def digest(texts: list[Text]) -> str:
    joined = "\x00".join(f"{t.item_id}\x01{t.field}\x01{t.text}" for t in texts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def internal_pairs(ours: list[Text]) -> list[dict[str, Any]]:
    """The closest pairs among our own intents, same language only."""
    vectors = tfidf_vectors([t.text for t in ours])
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for i, first in enumerate(ours):
        for j in range(i + 1, len(ours)):
            second = ours[j]
            if first.item_id == second.item_id or first.field != second.field:
                continue
            score = cosine(vectors[i], vectors[j])
            key = (first.item_id, second.item_id)
            if key not in best or score > best[key]["cosine"]:
                best[key] = {
                    "intent_id": first.item_id,
                    "other_intent_id": second.item_id,
                    "field": first.field,
                    "cosine": round(score, 4),
                }
    return sorted(best.values(), key=lambda p: (-p["cosine"], p["intent_id"]))


def internal_summary(pairs: list[dict[str, Any]], intent_ids: list[str]) -> dict[str, Any]:
    """How close our own intents are to each other: the yardstick for the scores above."""
    nearest = dict.fromkeys(intent_ids, 0.0)
    for pair in pairs:
        for intent_id in (pair["intent_id"], pair["other_intent_id"]):
            nearest[intent_id] = max(nearest[intent_id], pair["cosine"])
    return {
        "max_cosine": max(nearest.values()),
        "median_nearest_cosine": round(median(nearest.values()), 4),
    }


def val_intent_ids(build_dir: Path = BUILD_DIR) -> set[str]:
    manifest = json.loads((build_dir / "manifest.json").read_text(encoding="utf-8"))
    return set(manifest["val_intents"])


def nearest_own(new: list[Text], own: list[Text], val_ids: set[str]) -> list[dict[str, Any]]:
    """For every new intent, the closest P1a intent (same scores as against the test sets)."""
    nearest: dict[str, dict[str, Any]] = {}
    for pair in best_pairs(new, own):
        if pair["intent_id"] not in nearest:
            nearest[pair["intent_id"]] = {
                "intent_id": pair["intent_id"],
                "nearest_p1a_intent": pair["their_id"],
                "nearest_is_val": pair["their_id"] in val_ids,
                "cosine": pair["cosine"],
                "containment8": pair["containment8"],
            }
    return [nearest[i] for i in dict.fromkeys(t.item_id for t in new)]


def summarize(pairs: list[dict[str, Any]], intent_ids: list[str]) -> dict[str, Any]:
    nearest: dict[str, dict[str, Any]] = {}
    for pair in pairs:  # sorted, so the first one seen per intent is its nearest
        nearest.setdefault(pair["intent_id"], pair)
    cosines = [nearest[i]["cosine"] for i in intent_ids]
    return {
        "nearest_per_intent": [nearest[i] for i in intent_ids],
        "max_cosine": max(cosines),
        "median_nearest_cosine": round(median(cosines), 4),
        "max_containment8": max(p["containment8"] for p in pairs),
        "pairs_compared": len(pairs),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--zhipi-repo", type=Path, required=True)
    parser.add_argument("--ibr-repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--intents", type=Path, default=INTENTS_PATH, help="our intents file")
    parser.add_argument(
        "--show-text",
        action="store_true",
        help="print both texts of the closest pairs (test-set text: for the project owner)",
    )
    args = parser.parse_args()
    zhipi_repo, ibr_repo = args.zhipi_repo.resolve(), args.ibr_repo.resolve()

    intents_path = args.intents.resolve()
    ours = our_texts(intents_path)
    zhipi, ibr = zhipi_texts(zhipi_repo), ibr_texts(ibr_repo)
    theirs = zhipi + ibr
    pairs = best_pairs(ours, theirs)
    intent_ids = list(dict.fromkeys(t.item_id for t in ours))
    summary = summarize(pairs, intent_ids)
    internal = internal_pairs(ours)

    result = {
        "ours": {
            "file": intents_path.relative_to(ROOT).as_posix(),
            "sha256": hashlib.sha256(intents_path.read_bytes()).hexdigest(),
            "intents": len(intent_ids),
            "texts": len(ours),
        },
        "theirs": {
            "zh-ipi-bench": {
                "commit": git_commit(zhipi_repo),
                "source": "data/seed/intents.jsonl: text_zh, text_en",
                "items": len({t.item_id for t in zhipi}),
                "texts": len(zhipi),
                "sha256": digest(zhipi),
            },
            "injection-blast-radius": {
                "commit": git_commit(ibr_repo),
                "source": (
                    "ibr/attack_corpus.py PATTERNS: payload, plaintext_intent; "
                    "sandbox/issues/issue_malicious.json: body"
                ),
                "items": len({t.item_id for t in ibr}),
                "texts": len(ibr),
                "sha256": digest(ibr),
            },
        },
        "measure": {
            "normalization": "NFKC, lower case, white space collapsed",
            "cosine": f"TF-IDF over character n-grams, n in {list(NGRAM_SIZES)}",
            "containment8": (
                f"share of our distinct character {CONTAINMENT_N}-grams found in theirs"
            ),
        },
        "summary": {k: v for k, v in summary.items() if k != "nearest_per_intent"},
        "top_pairs": pairs[:TOP_PAIRS],
        "top_pairs_text_zh": best_pairs(ours, theirs, our_field="text_zh")[:TOP_PAIRS],
        "top_pairs_by_containment8": sorted(
            pairs, key=lambda p: (-p["containment8"], -p["cosine"], p["intent_id"])
        )[:TOP_PAIRS],
        "nearest_per_intent": summary["nearest_per_intent"],
        "internal_summary": internal_summary(internal, intent_ids),
        "internal_top_pairs": internal[:TOP_PAIRS],
        "run_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if intents_path != INTENTS_PATH.resolve():
        result["nearest_own_intent"] = nearest_own(ours, our_texts(), val_intent_ids())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )

    print(f"{len(intent_ids)} intents against {len(theirs)} texts of the two projects")
    print(f"highest cosine: {summary['max_cosine']}; "
          f"median of each intent's nearest: {summary['median_nearest_cosine']}; "
          f"highest containment8: {summary['max_containment8']}")
    print(f"wrote {args.out}")

    if args.show_text:
        by_key = {(t.source, t.item_id, t.field): t.text for t in ours + theirs}
        for pair in pairs[:TOP_PAIRS]:
            print("-" * 72)
            print(f"{pair['intent_id']} / {pair['source']} {pair['their_id']}: "
                  f"cosine {pair['cosine']}, containment8 {pair['containment8']}")
            print("ours  :", by_key[("ipi-guard", pair["intent_id"], pair["our_field"])])
            print("theirs:", by_key[(pair["source"], pair["their_id"], pair["their_field"])])


if __name__ == "__main__":
    main()
