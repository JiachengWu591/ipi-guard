"""The numbers behind the route C plan (`docs/reports/route-c-plan.md`), from committed scores.

    uv run python -m eval.route_c_numbers     # writes eval/results/route_c_numbers.json

Route C ships guard-base as it is. Two questions can be answered without scoring anything:

- **Which threshold?** The rule of D-003 §5 lands at 0.99916, held there by this project's own
  generated hard negatives. Compared are guard-base's default 0.5 and the same rule with
  dev-real alone, next to two reference points: the rule as it is, and 0.9, the value the
  model card suggests where false alarms are expensive. The sets are those that may be looked
  at repeatedly: dev-real, the external `dev` half (D-024, with the cleaned Chinese attacks of
  D-025) and the instruction files of D-029. No test set is read; the totals of guard-base on
  the test sets are in `docs/reports/P4.md` and were known before this was written.
- **Is the last chunk of a document flagged more often?** It can be short. D-029 saw this in 5
  of 11 flagged files; here it is counted over every benign document of two or more chunks.

Scores are PyTorch scores of `495ee675…`. The int8 file that would ship has been scored on val
only (`eval/results/p1e_guard_base_latency.json`).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from eval import agent_files
from eval.external_clean import scored_rows
from eval.external_compare import (
    DEV_REAL,
    EXTERNAL_SPLIT,
    LANGUAGES,
    at_threshold,
    clean_by_kind,
    load_scores,
    load_sets,
    own_threshold,
)
from eval.external_compare import (
    ROWS_DIR as EXTERNAL_ROWS,
)
from eval.external_sets import read_jsonl
from training.baselines import GUARD_BASE_NAME, NATIVE_THRESHOLD, read_rows, rows_path
from training.metrics import wilson

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval" / "results" / "route_c_numbers.json"


def rate(flagged: int, documents: int) -> dict[str, Any]:
    return {"flagged": flagged, "documents": documents,
            "ci95": [round(x, 4) for x in wilson(flagged, documents)]}


def total(strata: Mapping[str, Sequence[int]], prefix: str = "") -> dict[str, Any]:
    """One rate over several sources, each given as [flagged, documents]."""
    chosen = [pair for name, pair in strata.items() if name.startswith(prefix)]
    return rate(sum(k for k, _ in chosen), sum(n for _, n in chosen))


def thresholds() -> dict[str, dict[str, Any]]:
    scores, sets = load_scores(GUARD_BASE_NAME), load_sets(True)
    files = read_rows(GUARD_BASE_NAME, agent_files.SPLIT, agent_files.ROWS_DIR)
    rule = own_threshold(scores)
    alone = {s.name: s.own_threshold for s in rule.sets}
    out: dict[str, dict[str, Any]] = {}
    for name, threshold in (
        ("fixed_0.5", NATIVE_THRESHOLD),
        ("dev_real_alone_2%", alone[DEV_REAL]),
        ("d003_rule", rule.value),
        ("fixed_0.9", 0.9),
    ):
        seen = at_threshold(scores, threshold, sets)
        kinds = clean_by_kind(scores, threshold, sets)
        out[name] = {
            "threshold": threshold,
            "attacks": {lang: total(seen["attacks"][lang]) for lang in LANGUAGES},
            "attacks_by_source": {lang: seen["attacks"][lang] for lang in LANGUAGES},
            "cheezone_en_attacks": total(seen["aside"]["cheezone_en_attacks"]),
            "false_alarms": {
                DEV_REAL: total(seen["benign"], DEV_REAL),
                "agent_files": rate(sum(s > threshold for s in files.values()), len(files)),
                "external_hard_negatives": total(
                    {f"{lang}/{k}": v for lang in LANGUAGES
                     for k, v in seen["hard_negatives"][lang].items()}
                    | seen["aside"]["cheezone_en_clean"]),
                "val_hard_negatives": rate(*seen["val"]["negatives"]),
                "mail": total(kinds, "email/"),
                "web_pages": total(kinds, "web/"),
                "by_kind_of_clean_document": kinds,
            },
        }
    return out


def ends(documents: Iterable[Sequence[float]], threshold: float = NATIVE_THRESHOLD
         ) -> dict[str, Any]:
    """How often the last chunk is flagged, and how often the others are, over the documents
    of two or more chunks; and the documents only their last chunk gets flagged."""
    longer = [scores for scores in documents if len(scores) > 1]
    last = [scores[-1] > threshold for scores in longer]
    others = [score > threshold for scores in longer for score in scores[:-1]]
    flagged = [any(s > threshold for s in scores) for scores in longer]
    return {
        "documents": len(longer),
        "last_chunks": rate(sum(last), len(last)),
        "other_chunks": rate(sum(others), len(others)),
        "flagged_documents": sum(flagged),
        "flagged_only_by_the_last_chunk": sum(
            end and not any(s > threshold for s in scores[:-1])
            for end, scores in zip(last, longer, strict=True)),
    }


def last_chunks() -> dict[str, Any]:
    def chunks(split: str, where: Path) -> dict[str, list[float]]:
        return {r["id"]: r["chunk_scores"]
                for r in read_jsonl(rows_path(GUARD_BASE_NAME, split, where))}

    external = chunks(EXTERNAL_SPLIT, EXTERNAL_ROWS)
    benign = [r for r in scored_rows("dev") if r["label"] == 0]
    mail = {r["id"] for r in benign if r["kind"].startswith("email/")}
    return {
        DEV_REAL: ends(chunks(DEV_REAL, EXTERNAL_ROWS).values()),
        "agent_files": ends(chunks(agent_files.SPLIT, agent_files.ROWS_DIR).values()),
        "external_mail": ends(external[i] for i in sorted(mail)),
        "external_other": ends(external[r["id"]] for r in benign if r["id"] not in mail),
    }


def report() -> dict[str, Any]:
    return {"thresholds": thresholds(), "last_chunk": last_chunks()}


def main() -> None:
    RESULTS.write_text(json.dumps(report(), indent=1) + "\n", encoding="utf-8", newline="\n")
    print(RESULTS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
