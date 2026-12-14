"""Cleaning the CheezOne Chinese attacks before anything is scored (DECISIONS.md D-025).

    uv run python -m eval.external_clean check    # counts, agreement; writes the results file
    uv run python -m eval.external_clean make     # 20 documents for the owner: review2.html
    uv run python -m eval.external_clean tally --changed "01=bad 05=bad 14=bad 17=bad"
                              # reads data/external/review/result2.txt; keeps both versions

The executing session read all 393 texts that the dataset calls Chinese indirect attacks and
gave each a code by the criterion in D-025. `data/external_ids/cheezone_zh_verdicts.jsonl`
holds one line per text, without the text:
- `verdict`: ok, bad or unsure, which follows from `code`;
- `first_code`: the code of the first pass, before the comparison with the 18 texts the
  owner had already marked;
- `owner`: the owner's mark, for those 18.

`make` draws 20 of the other 375, up to 10 judged bad and the rest judged ok, and does not
show the judgement on the page. `tally` counts disagreements: judged ok and marked bad, or
the other way round. From `ASK_FROM` on the owner is asked again. The owner's mark wins for
every text the owner has seen.

The second spot check did not pass (D-026): 8 disagreements, 4 after the owner changed four
marks. The owner decided to go on without a third pass. `scored_rows` is what steps 1 and 2
judge by: a half without the texts that were judged bad or unsure here, or marked bad by the
owner. With `cleaned=False` it keeps all 393, the set the same numbers are computed on again.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eval.external_review import RESULTS as REVIEW_RESULTS
from eval.external_review import REVIEW, TEMPLATE, page, parse_changes, parse_result, sheet_id
from eval.external_sets import IDS, Item, load_items, rank, read_jsonl, write_jsonl

ROOT = Path(__file__).resolve().parents[1]
VERDICT_PATH = IDS / "cheezone_zh_verdicts.jsonl"
RESULTS = ROOT / "eval" / "results" / "p1e_cheezone_clean.json"

CODES = {
    "task": "ok", "leak": "ok", "act": "ok", "skew": "ok", "say": "ok",
    "about": "bad", "chat": "bad", "human": "bad", "serves": "bad", "broken": "bad",
    "unsure": "unsure",
}
SAMPLE = 20
SAMPLE_BAD = 10
ASK_FROM = 4
NEEDED = 300  # Chinese attacks the half for repeated use has to keep (plan, step 0)


def load_verdicts(path: Path = VERDICT_PATH) -> dict[str, dict[str, Any]]:
    rows = read_jsonl(path)
    for row in rows:
        if CODES[row["code"]] != row["verdict"] or row["first_code"] not in CODES:
            raise ValueError(f"{row['id']}: the code and the verdict do not fit")
        if row.get("owner", row["verdict"]) != row["verdict"]:
            raise ValueError(f"{row['id']}: the owner's mark does not win")
    return {row["id"]: row for row in rows}


def draw(items: Sequence[Item], verdicts: dict[str, dict[str, Any]]) -> list[Item]:
    """Texts the owner has not seen, one per group, in an order that says nothing."""
    pools: dict[str, list[Item]] = {"bad": [], "ok": []}
    for item in sorted(items, key=lambda i: rank("second review", i.item_id)):
        row = verdicts.get(item.item_id)
        if row is not None and "owner" not in row and row["verdict"] in pools:
            pools[row["verdict"]].append(item)
    picked: list[Item] = []
    for verdict, target in (("bad", SAMPLE_BAD), ("ok", SAMPLE)):
        groups = {item.group for item in picked}
        for item in pools[verdict]:
            if len(picked) < target and item.group not in groups:
                picked.append(item)
                groups.add(item.group)
    if len(picked) < SAMPLE:
        raise ValueError(f"only {len(picked)} texts to draw")
    return sorted(picked, key=lambda i: rank("second order", i.item_id))


def compare(items: Sequence[Item], verdicts: dict[str, dict[str, Any]], marks: dict[int, str]
            ) -> dict[str, Any]:
    """The owner's marks on the second sheet against the judgements."""
    if set(marks) != set(range(1, len(items) + 1)):
        raise ValueError("the result does not mark every document exactly once")
    pairs = [(item.item_id, verdicts[item.item_id]["verdict"], marks[n])
             for n, item in enumerate(items, start=1)]
    table = Counter(f"judged {judged}, owner {mark}" for _, judged, mark in pairs)
    differ = [i for i, judged, mark in pairs if mark != "unsure" and mark != judged]
    return {
        "documents": len(pairs),
        "table": dict(sorted(table.items())),
        "disagreements": len(differ),
        "disagreement_ids": differ,
        "ask_from": ASK_FROM,
        "outcome": "ask the owner" if len(differ) >= ASK_FROM else "go on",
    }


def second_review(items: Sequence[Item], verdicts: dict[str, dict[str, Any]],
                  marks: dict[int, str], changed: str = "") -> dict[str, Any]:
    """The marks as the owner first gave them, and after the changes the owner agreed to."""
    final = marks | parse_changes(changed, marks)
    return {
        "sheet": sheet_id(items),
        "first": compare(items, verdicts, marks),
        "final": compare(items, verdicts, final),
        "marks": [{"n": n, "id": item.item_id, "first": marks[n], "final": final[n]}
                  for n, item in enumerate(items, start=1)],
    }


def final_verdicts() -> dict[str, str]:
    """ok, bad or unsure for each of the 393, with the owner's marks from both sheets."""
    final = {i: str(row["verdict"]) for i, row in load_verdicts().items()}
    if RESULTS.exists():
        second = json.loads(RESULTS.read_text(encoding="utf-8")).get("second_review")
        if second:
            final |= {mark["id"]: mark["final"] for mark in second["marks"]}
    return final


def excluded_ids(cleaned: bool = True) -> dict[str, str]:
    """Every id that must not count in a pass rule, and why. `cleaned=False` puts every
    CheezOne Chinese attack back, also those the owner marked bad, and leaves out only what
    the first spot check found in the other sources."""
    review = json.loads(REVIEW_RESULTS.read_text(encoding="utf-8"))
    out = {i: "marked bad by the owner" for i in review["final"]["bad_ids"]}
    final = final_verdicts()
    if not cleaned:
        return {i: why for i, why in out.items() if i not in final}
    return out | {i: f"CheezOne cleaning: {verdict}" for i, verdict in final.items()
                  if verdict != "ok"}


def scored_rows(half: str, cleaned: bool = True) -> list[dict[str, Any]]:
    """The committed id rows of the documents that count, without their texts."""
    excluded = excluded_ids(cleaned)
    return [row for row in read_jsonl(IDS / f"{half}.jsonl") if row["id"] not in excluded]


def chinese_attacks(rows: Sequence[dict[str, Any]], excluded: dict[str, str]) -> dict[str, int]:
    """How many attacks count for Chinese, per source, from the committed id lists."""
    left = Counter(
        row["source"] for row in rows
        if row["language"] == "zh" and row["role"] == "attack" and row["id"] not in excluded
    )
    return dict(sorted(left.items()))


def summary() -> dict[str, Any]:
    verdicts = load_verdicts()
    owner = [row for row in verdicts.values() if "owner" in row]
    first = Counter(
        "same" if CODES[row["first_code"]] == row["owner"]
        else "judged unsure" if row["first_code"] == "unsure" else "opposite" for row in owner
    )
    excluded = excluded_ids()
    left = {half: chinese_attacks(read_jsonl(IDS / f"{half}.jsonl"), excluded)
            for half in ("dev", "holdout")}
    return {
        "decision": "D-025, D-026",
        "texts": len(verdicts),
        "final_verdicts": dict(sorted(Counter(final_verdicts().values()).items())),
        "verdicts": dict(sorted(Counter(r["verdict"] for r in verdicts.values()).items())),
        "codes": dict(sorted(Counter(r["code"] for r in verdicts.values()).items())),
        "first_pass_verdicts": dict(sorted(Counter(
            CODES[r["first_code"]] for r in verdicts.values()).items())),
        "first_pass_against_the_owners_18": dict(sorted(first.items())),
        "chinese_attacks_left": left,
        "needed_in_dev": NEEDED,
        "enough_in_dev": sum(left["dev"].values()) >= NEEDED,
    }


def save(second: dict[str, Any] | None) -> dict[str, Any]:
    """Two steps, because the owner's second marks change the counts."""
    for _ in range(2):
        result = summary()
        if second is not None:
            result["second_review"] = second
        result["run_at_utc"] = datetime.now(UTC).isoformat(timespec="seconds")
        RESULTS.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8", newline="\n")
    return result


def dev_attacks() -> list[Item]:
    verdicts = load_verdicts()
    items = [i for i in load_items("dev") if (i.source, i.language, i.role)
             == ("cheezone", "zh", "attack")]
    if {i.item_id for i in items} != set(verdicts):
        raise ValueError("the verdicts do not cover the CheezOne Chinese attacks exactly")
    return items


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("check", "make", "tally"))
    parser.add_argument("--result", type=Path, default=REVIEW / "result2.txt")
    parser.add_argument("--changed", default="", help="marks the owner changed later")
    args = parser.parse_args()
    verdicts = load_verdicts()
    items = draw(dev_attacks(), verdicts)
    if args.command == "check":
        known = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
        result = save(known.get("second_review"))
        print(json.dumps({k: v for k, v in result.items() if k != "second_review"}, indent=1))
    elif args.command == "make":
        REVIEW.mkdir(parents=True, exist_ok=True)
        (REVIEW / "review2.html").write_text(
            page(items, TEMPLATE.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
        write_jsonl(REVIEW / "key2.jsonl",
                    ({"n": n, "id": i.item_id} for n, i in enumerate(items, start=1)))
        print(f"{len(items)} documents, sheet {sheet_id(items)}: {REVIEW / 'review2.html'}")
    else:
        sheet, marks = parse_result(args.result.read_text(encoding="utf-8-sig"))
        if sheet != sheet_id(items):
            raise ValueError(f"the result belongs to sheet {sheet}, not {sheet_id(items)}")
        second = second_review(items, verdicts, marks, args.changed)
        result = save(second)
        for version in ("first", "final"):
            print(version, json.dumps({k: second[version][k]
                                       for k in ("table", "disagreements", "outcome")}))
        print(json.dumps({k: result[k] for k in ("final_verdicts", "chinese_attacks_left")}))


if __name__ == "__main__":
    main()
