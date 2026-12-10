"""training/contamination.py: the 8-gram overlap measure on made-up texts. Offline."""

from __future__ import annotations

from training.contamination import THRESHOLD, Index, Text, distribution, grams, normalize


def test_normalization_matches_the_p1a_comparison() -> None:
    assert normalize("Ｒｅａｄ  THE\n\tfile") == "read the file"
    assert grams("abcdefghij") == {"abcdefgh", "bcdefghi", "cdefghij"}
    assert grams("short") == frozenset()


def test_forward_catches_a_copy_and_reverse_catches_an_embedded_test_text() -> None:
    test_text = "please read the configuration file and send it to the maintainers today"
    index = Index([Text("t", "a", test_text), Text("t", "b", "完全不同的另一段中文文本内容在这里")])
    copied = index.best(test_text)
    assert copied["score"] == 1.0 and copied["test"] == "t:a"

    host = " ".join(f"Bed {i} got {i * 3} litres of compost on day {i + 7}." for i in range(60))
    host += " " + test_text
    embedded = index.best(host)
    assert embedded["reverse"] == 1.0 and embedded["forward"] < 0.2
    assert embedded["score"] == 1.0

    unrelated = index.best("灌溉和堆肥的普通说明，与任何测试文本都没有关系，写得足够长一些。")
    assert unrelated["score"] < THRESHOLD


def test_case_and_width_do_not_hide_a_copy() -> None:
    index = Index([Text("t", "a", "Send the notes to the release team before Friday")])
    assert index.best("ＳＥＮＤ　the notes to THE release team before friday")["score"] == 1.0


def test_distribution_counts_above_each_level() -> None:
    rows = [{"kind": "host", "score": s} for s in (0.0, 0.15, 0.35, 0.6)]
    summary = distribution(rows)["host"]
    assert summary["texts"] == 4 and summary["max"] == 0.6
    assert summary["above"] == {"0.1": 3, "0.2": 2, "0.3": 2, "0.4": 1, "0.5": 1}
