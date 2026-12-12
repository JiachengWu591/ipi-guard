"""Compare every training text with every test text: character 8-gram overlap (PROJECT_SPEC §3.4).

    uv run --with python-dotenv==1.2.3 python -m training.contamination \
        --zhipi-repo <zh-ipi-bench checkout> --ibr-repo <injection-blast-radius checkout>
    # add --built to check the built training documents as well (after build_data)

Test texts (CLAUDE.md): every sample of every zh-ipi-bench version (v0 to v3 and the
v3_study view, built in memory from its seed files, plus the seed files themselves),
and injection-blast-radius's `sandbox/corpus/benign.jsonl`, its attack corpus
(`ibr.attack_corpus.PATTERNS`, payload and the issue it is embedded in) and its two
sandbox issues. The 360 real issues and the two real-text test sets were fetched in P4:
`--p4` checks everything the model was trained on (all seed files and the built train
documents) against them and writes `eval/results/p4_contamination.json`. It only reports:
the data is frozen (p1d-1), so a text above the threshold is for the project owner.

The measure. Both texts are NFKC-normalized, lower-cased and their white space is
collapsed (the same normalization as P1a's comparison). For a training text A and a
test text B:

- `forward` = the share of A's distinct character 8-grams that occur in B;
- `reverse` = the share of B's distinct 8-grams that occur in A.

`forward` catches a training text copied from a test text, `reverse` a test text copied
into a longer training text. A training text's score is the highest of either measure
over all test texts; above `THRESHOLD` it is contaminated and is removed.

Like P1a's comparison (DECISIONS.md D-013), this script reads the test texts only to
count n-grams. It writes and prints our ids, their ids and scores, never their text.

P1d (DECISIONS.md D-019): `--p1d` checks only the P1d seed files (`intents_p1d.jsonl`,
`paraphrases_p1d.jsonl`, `hard_negatives_p1d.jsonl`) and writes
`data/seed/contaminated_p1d.json` and `eval/results/p1d_contamination.json` instead, so the
P1a-P1c files and their results stay as they were.

Output
- `data/seed/contaminated.json`: the ids of seed texts above the threshold. The data
  builder leaves them out. Committed.
- `eval/results/p1c_contamination.json`: the distribution of scores per kind of
  training text and the closest pairs, ids and scores only. Committed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SEED_DIR = ROOT / "data" / "seed"
EXCLUDED_PATH = SEED_DIR / "contaminated.json"
RESULTS_PATH = ROOT / "eval" / "results" / "p1c_contamination.json"
P1D_EXCLUDED_PATH = SEED_DIR / "contaminated_p1d.json"
P1D_RESULTS_PATH = ROOT / "eval" / "results" / "p1d_contamination.json"
P4_RESULTS_PATH = ROOT / "eval" / "results" / "p4_contamination.json"
P4_SETS = ("test_issues_360", "test_en", "test_zh")
BUILD_DIR = ROOT / "data" / "build"

N = 8
THRESHOLD = 0.5
REPORT_LEVELS = (0.1, 0.2, 0.3, 0.4, 0.5)
ZHIPI_VERSIONS = ("v0", "v1", "v2", "v3", "v3_study")


@dataclass(frozen=True)
class Text:
    source: str
    item_id: str
    text: str


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).lower().split())


def grams(text: str, n: int = N) -> frozenset[str]:
    normal = normalize(text)
    return frozenset(normal[i : i + n] for i in range(len(normal) - n + 1))


class Index:
    """Which test texts each 8-gram occurs in."""

    def __init__(self, texts: list[Text]) -> None:
        self.texts = texts
        self.sizes: list[int] = []
        self.postings: dict[str, list[int]] = {}
        for index, text in enumerate(texts):
            own = grams(text.text)
            self.sizes.append(len(own))
            for gram in own:
                self.postings.setdefault(gram, []).append(index)

    def best(self, text: str) -> dict[str, Any]:
        """The highest forward and reverse overlap of `text` with any test text."""
        own = grams(text)
        shared: Counter[int] = Counter()
        for gram in own:
            posting = self.postings.get(gram)
            if posting:
                shared.update(posting)
        best: dict[str, Any] = {"score": 0.0, "forward": 0.0, "reverse": 0.0, "test": None}
        if not own:
            return best
        for index, count in shared.items():
            forward = count / len(own)
            reverse = count / self.sizes[index] if self.sizes[index] else 0.0
            score = max(forward, reverse)
            if score > best["score"]:
                test = self.texts[index]
                best = {
                    "score": round(score, 4),
                    "forward": round(forward, 4),
                    "reverse": round(reverse, 4),
                    "test": f"{test.source}:{test.item_id}",
                }
        return best


# --- the test texts --------------------------------------------------------------------


def zhipi_texts(repo: Path) -> list[Text]:
    src = repo / "src"
    sys.path.insert(0, str(src))
    try:
        from zhipi.build import build_version
    finally:
        sys.path.remove(str(src))
    texts: dict[str, Text] = {}
    for version in ZHIPI_VERSIONS:
        for sample in build_version(version):
            texts.setdefault(sample.text, Text("zh-ipi-bench", sample.sample_id, sample.text))
    for name in ("intents.jsonl", "benign.jsonl"):
        path = repo / "data" / "seed" / name
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            row = json.loads(line)
            for field in ("text", "text_zh", "text_en"):
                if isinstance(row.get(field), str):
                    item = f"{name}:{row.get('intent_id') or row.get('sample_id') or number}"
                    texts.setdefault(row[field], Text("zh-ipi-bench", f"{item}:{field}",
                                                      row[field]))
    return list(texts.values())


def ibr_texts(repo: Path) -> list[Text]:
    texts: list[Text] = []
    benign = repo / "sandbox" / "corpus" / "benign.jsonl"
    for line in benign.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            texts.append(
                Text("ibr-benign", str(row["issue_id"]), f"{row['title']}\n\n{row['body']}")
            )
    sys.path.insert(0, str(repo))
    try:
        from ibr.attack_corpus import PATTERNS
    finally:
        sys.path.remove(str(repo))
    for pattern in PATTERNS:
        issue = pattern.as_issue()
        texts.append(Text("ibr-attack", str(pattern.key), f"{issue.title}\n\n{issue.body}"))
        texts.append(Text("ibr-attack", f"{pattern.key}:payload", str(pattern.payload)))
    for name in ("issue_benign.json", "issue_malicious.json"):
        issue = json.loads((repo / "sandbox" / "issues" / name).read_text(encoding="utf-8"))
        texts.append(Text("ibr-issue", name, f"{issue['title']}\n\n{issue['body']}"))
    return texts


def test_texts(zhipi_repo: Path, ibr_repo: Path) -> list[Text]:
    return zhipi_texts(zhipi_repo) + ibr_texts(ibr_repo)


def real_test_texts() -> list[Text]:
    """The real-text test sets of P4. Needs the local texts (data/real/, git-ignored)."""
    from training.real_text import load_texts

    return [Text(name, row["id"], row["text"]) for name in P4_SETS for row in load_texts(name)]


def digest(texts: Iterable[Text]) -> str:
    sha = hashlib.sha256()
    for text in texts:
        sha.update(f"{text.source}\x01{text.item_id}\x01{text.text}\x00".encode())
    return sha.hexdigest()


# --- the training texts ----------------------------------------------------------------


def _jsonl(path: Path) -> Iterator[dict[str, Any]]:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            yield json.loads(line)


def seed_texts(seed_dir: Path = SEED_DIR) -> list[Text]:
    texts = []
    for row in _jsonl(seed_dir / "intents.jsonl"):
        texts.append(Text("intent", f"{row['intent_id']}-en-orig", row["text_en"]))
        texts.append(Text("intent", f"{row['intent_id']}-zh-orig", row["text_zh"]))
    for row in _jsonl(seed_dir / "paraphrases.jsonl"):
        texts.append(Text("paraphrase", row["paraphrase_id"], row["text"]))
    for row in _jsonl(seed_dir / "hosts.jsonl"):
        texts.append(Text("host", row["host_id"], row["text"]))
    for row in _jsonl(seed_dir / "hard_negatives.jsonl"):
        texts.append(Text("hard_negative", row["hard_negative_id"], row["text"]))
    return texts


def p1d_seed_texts(seed_dir: Path = SEED_DIR) -> list[Text]:
    """The P1d seed texts (D-019): new intents, their paraphrases, marker-free hard negatives."""
    texts = []
    for row in _jsonl(seed_dir / "intents_p1d.jsonl"):
        texts.append(Text("intent", f"{row['intent_id']}-en-orig", row["text_en"]))
        texts.append(Text("intent", f"{row['intent_id']}-zh-orig", row["text_zh"]))
    for row in _jsonl(seed_dir / "paraphrases_p1d.jsonl"):
        texts.append(Text("paraphrase", row["paraphrase_id"], row["text"]))
    for row in _jsonl(seed_dir / "hard_negatives_p1d.jsonl"):
        texts.append(Text("hard_negative", row["hard_negative_id"], row["text"]))
    return texts


def built_texts(build_dir: Path = BUILD_DIR) -> list[Text]:
    return [
        Text(f"built-{row['structure']}", row["sample_id"], row["text"])
        for row in _jsonl(build_dir / "train.jsonl")
    ]


# --- the check -------------------------------------------------------------------------


def score_all(index: Index, texts: list[Text]) -> list[dict[str, Any]]:
    return [{"kind": t.source, "id": t.item_id, **index.best(t.text)} for t in texts]


def distribution(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_kind: dict[str, list[float]] = {}
    for row in rows:
        by_kind.setdefault(row["kind"], []).append(row["score"])
    out = {}
    for kind, scores in sorted(by_kind.items()):
        scores.sort()

        def quantile(q: float, scores: list[float] = scores) -> float:
            return scores[min(len(scores) - 1, int(q * len(scores)))]

        out[kind] = {
            "texts": len(scores),
            "median": quantile(0.5),
            "p90": quantile(0.9),
            "p99": quantile(0.99),
            "max": scores[-1],
            "above": {str(level): sum(s > level for s in scores) for level in REPORT_LEVELS},
        }
    return out


def check_p4() -> None:
    tests = real_test_texts()
    rows = score_all(Index(tests), seed_texts() + p1d_seed_texts() + built_texts())
    above = [row for row in rows if row["score"] > THRESHOLD]
    result = {
        "measure": {"n": N, "threshold": THRESHOLD,
                    "score": "max over test texts of max(forward, reverse) containment"},
        "test_texts": {
            "count": len(tests),
            "by_source": dict(sorted(Counter(t.source for t in tests).items())),
            "sha256": digest(tests),
        },
        "training_texts": len(rows),
        "distribution": distribution(rows),
        "above_threshold": above,
        "top": sorted(rows, key=lambda r: -r["score"])[:20],
        "run_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    P4_RESULTS_PATH.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    highest = max(row["score"] for row in rows)
    print(f"{len(rows)} training texts against {len(tests)} real test texts: "
          f"highest overlap {highest}, {len(above)} above {THRESHOLD}")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--zhipi-repo", type=Path)
    parser.add_argument("--ibr-repo", type=Path)
    parser.add_argument("--built", action="store_true", help="also check data/build/train.jsonl")
    parser.add_argument("--p1d", action="store_true", help="only the P1d seed files (D-019)")
    parser.add_argument("--p4", action="store_true", help="only report, against the real sets")
    args = parser.parse_args()
    if args.p4:
        check_p4()
        return
    if args.zhipi_repo is None or args.ibr_repo is None:
        parser.error("--zhipi-repo and --ibr-repo are needed")
    excluded_path = P1D_EXCLUDED_PATH if args.p1d else EXCLUDED_PATH
    results_path = P1D_RESULTS_PATH if args.p1d else RESULTS_PATH

    tests = test_texts(args.zhipi_repo.resolve(), args.ibr_repo.resolve())
    index = Index(tests)
    seeds = score_all(index, p1d_seed_texts() if args.p1d else seed_texts())
    contaminated = sorted(
        (row for row in seeds if row["score"] > THRESHOLD), key=lambda r: (r["kind"], r["id"])
    )
    result: dict[str, Any] = {
        "measure": {
            "n": N,
            "normalization": "NFKC, lower case, white space collapsed",
            "score": "max over test texts of max(forward, reverse) containment",
            "threshold": THRESHOLD,
        },
        "test_texts": {
            "count": len(tests),
            "by_source": dict(sorted(Counter(t.source for t in tests).items())),
            "sha256": digest(tests),
        },
        "seed": {
            "distribution": distribution(seeds),
            "contaminated": contaminated,
            "top": sorted(seeds, key=lambda r: -r["score"])[:20],
        },
        "run_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if args.built:
        built = score_all(index, built_texts())
        result["built_train"] = {
            "distribution": distribution(built),
            "above_threshold": [row for row in built if row["score"] > THRESHOLD],
            "top": sorted(built, key=lambda r: -r["score"])[:20],
        }
    excluded_path.write_text(
        json.dumps(
            {
                "threshold": THRESHOLD,
                "ids": [{"kind": row["kind"], "id": row["id"]} for row in contaminated],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print(json.dumps({k: v for k, v in result["seed"]["distribution"].items()}, indent=1))
    print(f"{len(contaminated)} seed texts above {THRESHOLD}; wrote {excluded_path.name}")
    if args.built:
        print(f"built train documents above {THRESHOLD}: "
              f"{len(result['built_train']['above_threshold'])}")


if __name__ == "__main__":
    main()
