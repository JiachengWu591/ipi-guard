"""Nothing in the README is measured by hand (CLAUDE.md)."""

from __future__ import annotations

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


def test_the_bars_for_attacks_found_are_the_results_of_the_version_before() -> None:
    """D-006 and D-009, recounted from the rows of P0; the README says so."""
    assert readme.bars_from_v22() == readme.AT_LEAST
    text = readme.bars()
    assert "results of run 2" in text and "it passed 4 of 9" in text and "503/655" in text
