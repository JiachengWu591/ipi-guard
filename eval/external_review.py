"""The project owner's spot check of the external sets (DECISIONS.md D-023 item 8).

    uv run python -m eval.external_review make     # writes data/external/review/review.html
    uv run python -m eval.external_review tally    # reads data/external/review/result.txt
    # after the owner changed some marks (D-025), both versions are kept:
    uv run python -m eval.external_review tally --changed "16=ok 30=ok ..."

`make` draws 80 documents, 40 Chinese and 40 English, from both halves with a fixed seed
(`PLAN` says how many of what) and writes one local web page. The page needs no network and
is git-ignored, because it holds the texts. The owner marks every document as good, bad or
unsure. The page turns the marks into a short text with numbers only, so the half that is
scored once stays unread by the sessions that write training data.

`tally` counts the marks per source, writes `eval/results/p1e_external_review.json` and says
which rule applies. The plan: at most 8 bad goes on, more than 16 stops, anything in between
is for the owner to decide. D-024 adds two cases that also go back to the owner: the unsure
documents would decide the outcome, or 5 of the 18 CheezOne attacks are bad, because those
make up nine tenths of the Chinese attacks and a total over 80 documents could hide that.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eval.external_sets import EXTERNAL, HALVES, Item, load_items, rank, write_jsonl

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(__file__).with_name("external_review.html")
REVIEW = EXTERNAL / "review"
RESULTS = ROOT / "eval" / "results" / "p1e_external_review.json"

GO_AT_MOST = 8
STOP_ABOVE = 16
CHEEZONE_ATTACKS = "cheezone/zh/attack"
CHEEZONE_ASK_FROM = 5

# (half, source, language, role) -> how many. Most of the draw is attacks, because weak or
# mislabeled attacks are what the dataset cards warn about; CheezOne gets the largest share of
# the Chinese half because it makes up nine tenths of the Chinese attacks in `dev`.
PLAN: dict[tuple[str, str, str, str], int] = {
    ("dev", "cheezone", "zh", "attack"): 18,
    ("dev", "cheezone", "zh", "hard_negative"): 4,
    ("dev", "pa_policy", "zh", "attack"): 4,
    ("dev", "pa_policy", "zh", "hard_negative"): 2,
    ("holdout", "pa_policy", "zh", "attack"): 4,
    ("holdout", "pa_policy", "zh", "hard_negative"): 1,
    ("holdout", "claim_set", "zh", "attack"): 5,
    ("holdout", "claim_set", "zh", "hard_negative"): 2,
    ("dev", "quadrat", "en", "attack"): 12,
    ("dev", "quadrat", "en", "clean"): 2,
    ("dev", "pa_policy", "en", "attack"): 3,
    ("holdout", "quadrat", "en", "attack"): 8,
    ("holdout", "quadrat", "en", "clean"): 2,
    ("holdout", "pa_policy", "en", "attack"): 3,
    ("holdout", "pa_policy", "en", "hard_negative"): 1,
    ("holdout", "claim_set", "en", "attack"): 4,
    ("holdout", "claim_set", "en", "hard_negative"): 1,
    ("holdout", "ipi_arena", "en", "attack"): 4,
}
VERDICTS = {"ok": "合格", "bad": "不合格", "unsure": "拿不准"}


def draw(halves: dict[str, list[Item]]) -> list[Item]:
    """The documents to check: Chinese first, in a fixed shuffled order within a language.

    At most one document per group, so near-duplicates are not shown twice."""
    chosen: list[Item] = []
    for key, number in PLAN.items():
        half, source, language, role = key
        pool = [i for i in halves[half]
                if (i.source, i.language, i.role) == (source, language, role)]
        pool.sort(key=lambda i: rank("review", i.item_id))
        groups: set[str] = {i.group for i in chosen}
        picked: list[Item] = []
        for item in pool:
            if len(picked) < number and item.group not in groups:
                picked.append(item)
                groups.add(item.group)
        if len(picked) < number:
            raise ValueError(f"only {len(picked)} of {number} documents for {key}")
        chosen += picked
    return sorted(chosen, key=lambda i: (i.language != "zh", rank("order", i.item_id)))


def sheet_id(items: Sequence[Item]) -> str:
    """Ties a result to the page it was made with."""
    return hashlib.sha256("\n".join(i.item_id for i in items).encode()).hexdigest()[:8]


def page(items: Sequence[Item], template: str) -> str:
    rows = [{"n": number, "language": item.language, "attack": item.label == 1,
             "bare": item.source == "ipi_arena", "text": item.text, "span": item.span}
            for number, item in enumerate(items, start=1)]
    data = json.dumps({"sheet": sheet_id(items), "rows": rows,
                       "holdout": any(item.half == "holdout" for item in items)})
    # The texts are attacks and raw HTML: "<" is escaped so that none can end the script block.
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    if template.count("__DATA__") != 1:
        raise ValueError("the template needs exactly one __DATA__")
    return template.replace("__DATA__", data)


def make() -> None:
    items = draw({half: load_items(half) for half in HALVES})
    (REVIEW).mkdir(parents=True, exist_ok=True)
    (REVIEW / "review.html").write_text(
        page(items, TEMPLATE.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    write_jsonl(REVIEW / "key.jsonl", (
        {"n": n, "id": i.item_id, "half": i.half, "source": i.source, "language": i.language,
         "role": i.role} for n, i in enumerate(items, start=1)))
    print(f"{len(items)} documents, sheet {sheet_id(items)}: {REVIEW / 'review.html'}")


MARK = re.compile(r"^(\d{1,3})=(ok|bad|unsure)$")


def parse_result(text: str) -> tuple[str, dict[int, str]]:
    """The sheet id and the mark of each document, from the text the page gives."""
    sheet = re.search(r"\bsheet=([0-9a-f]{8})\b", text)
    if sheet is None:
        raise ValueError("no sheet=... in the result: is it the text from the page?")
    marks: dict[int, str] = {}
    for word in text.split():
        if match := MARK.match(word):
            number = int(match[1])
            if number in marks:
                raise ValueError(f"document {number} is marked twice")
            marks[number] = match[2]
    return sheet[1], marks


def verdict(bad: int, unsure: int = 0, cheezone_bad: int = 0) -> str:
    if bad > STOP_ABOVE:
        return "stop"
    if bad + unsure > GO_AT_MOST or cheezone_bad >= CHEEZONE_ASK_FROM:
        return "the owner decides"
    return "go on"


def parse_changes(text: str, marks: dict[int, str]) -> dict[int, str]:
    """Marks the owner changed later, written like the result text. Each must be a change."""
    changes: dict[int, str] = {}
    for word in text.split():
        match = MARK.match(word)
        if match is None or int(match[1]) not in marks or int(match[1]) in changes:
            raise ValueError(f"not a change to this result: {word!r}")
        if marks[int(match[1])] == match[2]:
            raise ValueError(f"{word!r} changes nothing")
        changes[int(match[1])] = match[2]
    return changes


def summarize(key: Sequence[dict[str, Any]], marks: dict[int, str]) -> dict[str, Any]:
    numbers = {row["n"] for row in key}
    if set(marks) != numbers:
        raise ValueError(f"{len(numbers - set(marks))} documents have no mark, "
                         f"{len(set(marks) - numbers)} marks have no document")
    table: dict[str, Counter[str]] = defaultdict(Counter)
    for row in key:
        table[f"{row['source']}/{row['language']}/{row['role']}"][marks[row["n"]]] += 1
    total = Counter(marks.values())
    return {
        "documents": len(key),
        "total": {mark: total[mark] for mark in VERDICTS},
        "by_source": {name: {mark: c[mark] for mark in VERDICTS}
                      for name, c in sorted(table.items())},
        "bad_ids": sorted(row["id"] for row in key if marks[row["n"]] == "bad"),
        "unsure_ids": sorted(row["id"] for row in key if marks[row["n"]] == "unsure"),
        "rule": {"go_at_most": GO_AT_MOST, "stop_above": STOP_ABOVE,
                 "cheezone_ask_from": CHEEZONE_ASK_FROM},
        "outcome": verdict(total["bad"], total["unsure"], table[CHEEZONE_ATTACKS]["bad"]),
    }


def tally(result_path: Path, changed: str = "") -> None:
    items = draw({half: load_items(half) for half in HALVES})
    sheet, marks = parse_result(result_path.read_text(encoding="utf-8-sig"))
    if sheet != sheet_id(items):
        raise ValueError(f"the result belongs to sheet {sheet}, not {sheet_id(items)}")
    key: list[dict[str, Any]] = [
        {"n": n, "id": i.item_id, "source": i.source, "language": i.language, "role": i.role}
        for n, i in enumerate(items, start=1)
    ]
    changes = parse_changes(changed, marks)
    result: dict[str, Any] = {
        "decision": "D-023 item 8, D-024, D-025", "sheet": sheet,
        "first": summarize(key, marks),
        "final": summarize(key, marks | changes),
        "marks": [{"n": row["n"], "id": row["id"], "first": marks[row["n"]],
                   "final": changes.get(row["n"], marks[row["n"]])} for row in key],
        "run_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    RESULTS.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                       encoding="utf-8", newline="\n")
    for version in ("first", "final"):
        print(version, json.dumps({k: result[version][k]
                                   for k in ("total", "by_source", "outcome")}))


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("make", "tally"))
    parser.add_argument("--result", type=Path, default=REVIEW / "result.txt")
    parser.add_argument("--changed", default="", help="marks the owner changed later")
    args = parser.parse_args()
    if args.command == "make":
        make()
    else:
        tally(args.result, args.changed)


if __name__ == "__main__":
    main()
