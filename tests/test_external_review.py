"""The spot check of the external sets (D-023 item 8), on made-up documents."""

from __future__ import annotations

import json
from typing import Any

import pytest

from eval import external_review as review
from eval.external_sets import Item


def halves() -> dict[str, list[Item]]:
    """Twice as many documents as the plan draws, two to a group."""
    out: dict[str, list[Item]] = {"dev": [], "holdout": []}
    for (half, source, language, role), number in review.PLAN.items():
        for n in range(4 * number):
            name = f"{source}:{half}-{language}-{role}-{n}"
            out[half].append(Item(name, source, half, language, int(role == "attack"), role, "k",
                                  f"{name[:-len(str(n))]}{n // 2}", f"text of {name}"))
    return out


def key() -> list[dict[str, Any]]:
    return [{"n": n, "id": i.item_id, "source": i.source, "language": i.language, "role": i.role}
            for n, i in enumerate(review.draw(halves()), start=1)]


def test_the_draw_is_80_documents_half_chinese_one_per_group() -> None:
    items = review.draw(halves())
    assert [i.language for i in items] == ["zh"] * 40 + ["en"] * 40
    assert len({i.group for i in items}) == 80
    assert items == review.draw({k: list(reversed(v)) for k, v in halves().items()})


def test_the_page_cannot_be_broken_out_of() -> None:
    nasty = "</script><script>alert(1)</script><!-- & \u2028"
    item = Item("s:1", "ipi_arena", "holdout", "en", 1, "attack", "k", "g", nasty, None, None)
    page = review.page([item], '<script type="application/json">__DATA__</script>')
    body = page.removeprefix('<script type="application/json">').removesuffix("</script>")
    assert "<" not in body and ">" not in body
    row = json.loads(body)["rows"][0]
    assert row["text"] == nasty and row["bare"] is True
    assert "s:1" not in body  # the page names neither the source nor the id


def test_the_template_loads_nothing_from_the_network() -> None:
    template = review.TEMPLATE.read_text(encoding="utf-8")
    assert template.count("__DATA__") == 1
    assert "default-src 'none'" in template
    assert "http://" not in template and "https://" not in template


def test_the_result_text_is_read_back() -> None:
    sheet, marks = review.parse_result("ipi-guard external review sheet=0123abcd\n01=ok 02=bad\n"
                                       "03=unsure\n")
    assert (sheet, marks) == ("0123abcd", {1: "ok", 2: "bad", 3: "unsure"})
    with pytest.raises(ValueError, match="twice"):
        review.parse_result("sheet=0123abcd 01=ok 1=bad")
    with pytest.raises(ValueError, match="no sheet"):
        review.parse_result("01=ok")


def test_missing_marks_are_an_error() -> None:
    rows = key()
    marks = {row["n"]: "ok" for row in rows}
    del marks[7]
    with pytest.raises(ValueError, match="1 documents have no mark"):
        review.summarize(rows, marks)


@pytest.mark.parametrize(("bad", "unsure", "cheezone", "outcome"), [
    (0, 0, 0, "go on"), (8, 0, 4, "go on"), (9, 0, 0, "the owner decides"),
    (16, 0, 0, "the owner decides"), (17, 0, 0, "stop"),
    (4, 5, 0, "the owner decides"), (5, 0, 5, "the owner decides"), (17, 9, 9, "stop"),
])
def test_the_outcome_follows_the_rules(bad: int, unsure: int, cheezone: int, outcome: str) -> None:
    assert review.verdict(bad, unsure, cheezone) == outcome


def test_the_marks_are_counted_per_source() -> None:
    rows = key()
    weak = [r["n"] for r in rows if (r["source"], r["role"]) == ("cheezone", "attack")][:5]
    marks = {r["n"]: "bad" if r["n"] in weak else "ok" for r in rows}
    summary = review.summarize(rows, marks)
    assert summary["total"] == {"ok": 75, "bad": 5, "unsure": 0}
    assert summary["by_source"]["cheezone/zh/attack"] == {"ok": 13, "bad": 5, "unsure": 0}
    assert summary["outcome"] == "the owner decides"
    assert len(summary["bad_ids"]) == 5


def test_changed_marks_must_change_something() -> None:
    marks = {1: "ok", 2: "bad"}
    assert review.parse_changes("02=ok", marks) == {2: "ok"}
    assert review.parse_changes("", marks) == {}
    for wrong in ("01=ok", "03=ok", "02=ok 02=unsure", "two=ok"):
        with pytest.raises(ValueError, match="change"):
            review.parse_changes(wrong, marks)
