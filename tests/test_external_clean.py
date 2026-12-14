"""Cleaning the CheezOne Chinese attacks (D-025), on made-up texts and the committed ids."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from eval import external_clean as clean
from eval.external_review import RESULTS as REVIEW_RESULTS
from eval.external_review import VERDICTS
from eval.external_sets import IDS, Item, read_jsonl, write_jsonl


def made_up(ok: int = 40, bad: int = 30) -> tuple[list[Item], dict[str, dict[str, Any]]]:
    items, verdicts = [], {}
    for n in range(ok + bad + 5):
        code = "act" if n < ok else "human" if n < ok + bad else "unsure"
        name = f"cheezone:made-up-{n}"
        items.append(Item(name, "cheezone", "dev", "zh", 1, "attack", "k", name, f"text {n}"))
        verdicts[name] = {"id": name, "verdict": clean.CODES[code], "code": code,
                          "first_code": code}
    return items, verdicts


def test_every_code_gives_a_mark_the_owner_can_give() -> None:
    assert set(clean.CODES.values()) == set(VERDICTS)


def test_the_draw_has_ten_of_each_and_nothing_the_owner_has_seen() -> None:
    items, verdicts = made_up()
    for name in list(verdicts)[:20] + list(verdicts)[40:55]:
        verdicts[name]["owner"] = verdicts[name]["verdict"]
    picked = clean.draw(items, verdicts)
    assert Counter(verdicts[i.item_id]["verdict"] for i in picked) == {"ok": 10, "bad": 10}
    assert not any("owner" in verdicts[i.item_id] for i in picked)
    assert picked == clean.draw(list(reversed(items)), verdicts)


def test_with_few_bad_texts_the_rest_are_good_ones() -> None:
    items, verdicts = made_up(ok=40, bad=3)
    picked = clean.draw(items, verdicts)
    assert Counter(verdicts[i.item_id]["verdict"] for i in picked) == {"ok": 17, "bad": 3}


@pytest.mark.parametrize(("flips", "outcome"), [(3, "go on"), (4, "ask the owner")])
def test_four_disagreements_go_back_to_the_owner(flips: int, outcome: str) -> None:
    items, verdicts = made_up()
    picked = clean.draw(items, verdicts)
    other = {"ok": "bad", "bad": "ok"}
    marks = {}
    for n, item in enumerate(picked, start=1):
        judged = verdicts[item.item_id]["verdict"]
        marks[n] = other[judged] if n <= flips else "unsure" if n == 20 else judged
    result = clean.compare(picked, verdicts, marks)
    assert (result["disagreements"], result["outcome"]) == (flips, outcome)
    del marks[5]
    with pytest.raises(ValueError, match="every document"):
        clean.compare(picked, verdicts, marks)


def test_both_versions_of_the_second_marks_are_kept() -> None:
    items, verdicts = made_up()
    picked = clean.draw(items, verdicts)
    marks = {n: "ok" for n in range(1, 21)}
    first_bad = next(n for n, i in enumerate(picked, 1)
                     if verdicts[i.item_id]["verdict"] == "bad")
    result = clean.second_review(picked, verdicts, marks, f"{first_bad}=bad")
    assert [result[v]["disagreements"] for v in ("first", "final")] == [10, 9]
    changed = [m for m in result["marks"] if m["first"] != m["final"]]
    assert [(m["n"], m["first"], m["final"]) for m in changed] == [(first_bad, "ok", "bad")]


def test_the_committed_second_spot_check() -> None:
    """D-026: not passed before or after the four changes; the owner's mark wins."""
    second = json.loads(clean.RESULTS.read_text(encoding="utf-8"))["second_review"]
    assert [second[v]["disagreements"] for v in ("first", "final")] == [8, 4]
    assert all(second[v]["outcome"] == "ask the owner" for v in ("first", "final"))
    final = clean.final_verdicts()
    assert Counter(final.values()) == {"ok": 208, "bad": 158, "unsure": 27}
    assert all(final[m["id"]] == m["final"] for m in second["marks"])


def test_a_verdict_has_to_fit_its_code_and_the_owner(tmp_path: Path) -> None:
    good = {"id": "a", "verdict": "bad", "code": "chat", "first_code": "act", "owner": "bad"}
    path = tmp_path / "verdicts.jsonl"
    write_jsonl(path, [good])
    assert clean.load_verdicts(path) == {"a": good}
    for wrong in ({"verdict": "ok"}, {"owner": "ok"}, {"first_code": "new"}):
        write_jsonl(path, [good | wrong])
        with pytest.raises(ValueError, match="a: the"):
            clean.load_verdicts(path)


def test_the_committed_verdicts_cover_the_chinese_attacks_and_hold_no_text() -> None:
    verdicts = clean.load_verdicts()
    rows = read_jsonl(IDS / "dev.jsonl")
    wanted = {r["id"] for r in rows
              if (r["source"], r["language"], r["role"]) == ("cheezone", "zh", "attack")}
    assert set(verdicts) == wanted and len(wanted) == 393
    assert all(set(r) <= {"id", "verdict", "code", "first_code", "owner"}
               for r in verdicts.values())
    review = json.loads(REVIEW_RESULTS.read_text(encoding="utf-8"))
    owner = {m["id"]: m["final"] for m in review["marks"] if m["id"] in verdicts}
    assert owner == {i: r["owner"] for i, r in verdicts.items() if "owner" in r}


def test_what_is_excluded_leaves_the_committed_counts() -> None:
    result = json.loads(clean.RESULTS.read_text(encoding="utf-8"))
    excluded = clean.excluded_ids()
    for half in ("dev", "holdout"):
        left = clean.chinese_attacks(read_jsonl(IDS / f"{half}.jsonl"), excluded)
        assert left == result["chinese_attacks_left"][half]


def test_the_cleaned_and_the_uncleaned_set_differ_in_chinese_attacks_only() -> None:
    cleaned, everything = (
        Counter((r["source"], r["language"], r["role"]) for r in clean.scored_rows("dev", c))
        for c in (True, False)
    )
    attacks = ("cheezone", "zh", "attack")
    assert (cleaned.pop(attacks), everything.pop(attacks)) == (208, 393)
    assert cleaned == everything
    assert cleaned["pa_policy", "zh", "attack"] == 33
