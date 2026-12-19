"""Nothing in the README is measured by hand (CLAUDE.md)."""

from __future__ import annotations

import json

import pytest

from eval import readme, verify


def test_the_readme_shows_what_the_results_give() -> None:
    shown = readme.README.read_text(encoding="utf-8")
    assert verify.fill(shown, readme.blocks()) == shown


def test_a_rate_shows_count_share_and_interval() -> None:
    scores = [0.9] * 3 + [0.5] * 97  # 0.5 is not above the threshold
    assert readme.share(scores, 0.5, interval=False) == "3/100 (3.0%)"
    assert readme.share(scores, 0.5, interval=True) == "3/100 (3.0%; 1.0 to 8.5)"


def test_the_known_gates_of_the_version_before() -> None:
    assert "passes 7 of our 9 quality gates" in readme.known_before()


def test_the_tables_are_about_the_default_file_or_say_which() -> None:
    """D-040 changed the default. Nothing was scored again, so some tables stay about int8."""
    assert readme.default_file() == "ipiscan_fp32"
    note = "**This table is about `int8`, not about the default file.**"
    shown = readme.blocks()
    assert {name for name, text in shown.items() if note in text} == {
        "readme_sealed", "readme_inside"}
    assert readme.measured_with("fp32") == ""
    assert "| Attacks found, Chinese benchmark | at least 510/655 | 583/655 | yes | 572/655 |" in (
        shown["readme_gates"])
    assert "229/667" in shown["readme_weak"]
    assert "was made for `int8`" in shown["readme_bars"]
    assert "the scores were known" in shown["readme_bars"]


def test_the_machines_are_those_of_the_results() -> None:
    found = readme.results("real_model_machines")["machines"]
    assert len(found) >= 3 and readme.machines().count("**refused**") == sum(
        m["int8"]["result"] == "refused" for m in found)
    for one in found:  # a file works exactly if it is within the tolerance
        for name in ("fp32", "int8"):
            gap = one[name]["largest_gap"]
            assert gap is None or (gap <= 0.02) == (one[name]["result"] == "works")


def test_the_bars_for_attacks_found_are_the_results_of_the_version_before() -> None:
    """D-006 and D-009, recounted from the rows of P0; the README says so."""
    assert readme.bars_from_v22() == readme.AT_LEAST
    text = readme.bars()
    assert "results of run 2" in text and "it passed 4 of 9" in text and "503/655" in text


def test_source_code_is_in_the_readme_and_not_in_the_model_card() -> None:
    """D-042: the card stays as it was uploaded."""
    shown = readme.blocks()
    assert "readme_code" in shown and "readme_code" not in readme.card_blocks(shown)
    assert "source code flagged" not in readme.CARD.read_text(encoding="utf-8")


def test_the_advice_for_code_follows_the_rule_fixed_beforehand(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    attacks = {"Attacks in Chinese documents": [0.95, 0.7, 0.1]}
    real, found = readme.results, readme.results("code_files")
    assert "**For code, use a threshold of 0.9**" in readme.source_code(attacks)
    assert "1 instead of 2 of 3 in Chinese documents" in readme.source_code(attacks)
    assert "Tests, generated files and tables of data were left out" in readme.source_code(attacks)
    worse = json.loads(json.dumps(found))
    worse["by_language"]["Java"]["0.9"]["flagged"] = 4  # of 75, above 5%
    monkeypatch.setattr(readme, "results", lambda n: worse if n == "code_files" else real(n))
    text = readme.source_code(attacks)
    assert "use a threshold of 0.9" not in text and "still flags more than 5%" in text


def test_the_first_screen_says_what_the_code_table_shows() -> None:
    found = readme.results("code_files")
    short, long = found["by_length"].values()
    assert long["0.5"]["flagged"] > short["0.5"]["flagged"]  # "mostly long files"
    assert "use a threshold of 0.9" in readme.blocks()["readme_code"]
    text = readme.README.read_text(encoding="utf-8")
    assert "**It flags some ordinary source code, mostly long files.** For code, use a" in text
