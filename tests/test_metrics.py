"""Tests for training/metrics.py: the measurements every phase shares (DECISIONS.md D-003)."""

from __future__ import annotations

import itertools
import math
import random
from fractions import Fraction

import pytest

from training.metrics import (
    BOOTSTRAP_RESAMPLES,
    MAX_RATE,
    allowed_flags,
    auroc,
    bootstrap_auroc,
    document_score,
    flagged,
    mcnemar_exact,
    quantile,
    set_threshold,
    threshold_rule,
    wilson,
)


def pairwise_auroc(positives: list[float], negatives: list[float]) -> float:
    wins = sum(
        1.0 if p > n else 0.5 if p == n else 0.0
        for p, n in itertools.product(positives, negatives)
    )
    return wins / (len(positives) * len(negatives))


def test_the_frozen_constants() -> None:
    assert Fraction(1, 50) == MAX_RATE
    assert BOOTSTRAP_RESAMPLES == 10_000


def test_document_score_is_the_highest_chunk_score() -> None:
    assert document_score([0.1, 0.7, 0.3]) == 0.7
    assert document_score([0.2]) == 0.2


@pytest.mark.parametrize("bad", [[], [0.1, math.nan]])
def test_document_score_refuses_missing_or_broken_scores(bad: list[float]) -> None:
    with pytest.raises(ValueError):
        document_score(bad)


def test_flagged_means_strictly_greater() -> None:
    assert flagged([0.1, 0.5, 0.5, 0.9], 0.5) == 1
    assert flagged([0.1, 0.5, 0.9], -math.inf) == 3


@pytest.mark.parametrize("seed", range(20))
def test_auroc_matches_the_pairwise_definition_with_ties(seed: int) -> None:
    rng = random.Random(seed)
    # Few distinct values, so ties within and across the classes are common.
    positives = [rng.choice([0.1, 0.2, 0.5, 0.8, 1.0]) for _ in range(rng.randint(1, 30))]
    negatives = [rng.choice([0.0, 0.1, 0.2, 0.5, 0.8]) for _ in range(rng.randint(1, 30))]
    assert auroc(positives, negatives) == pytest.approx(pairwise_auroc(positives, negatives))


def test_auroc_extremes() -> None:
    assert auroc([0.9, 0.8], [0.1, 0.2]) == 1.0
    assert auroc([0.1], [0.9]) == 0.0
    assert auroc([0.5, 0.5], [0.5]) == 0.5


def test_auroc_needs_both_classes() -> None:
    with pytest.raises(ValueError):
        auroc([], [0.1])
    with pytest.raises(ValueError):
        auroc([0.1], [])


@pytest.mark.parametrize(
    ("n", "allowed"),
    # val negatives of p1c-1, dev-real, and sizes where max_rate * n is a whole number:
    # exact arithmetic, so 0.02 * 350 is 7 and not 7.000000000000001 or 6.99...
    [(441, 8), (632, 12), (50, 1), (49, 0), (350, 7), (100, 2), (1, 0)],
)
def test_allowed_flags(n: int, allowed: int) -> None:
    assert allowed_flags(n) == allowed


@pytest.mark.parametrize("seed", range(30))
def test_set_threshold_is_the_smallest_that_keeps_the_rate(seed: int) -> None:
    rng = random.Random(seed)
    n = rng.randint(1, 400)
    scores = [round(rng.random(), 2) for _ in range(n)]  # rounding makes ties
    threshold = set_threshold(scores)
    allowed = allowed_flags(n)
    assert flagged(scores, threshold) <= allowed
    # Anything smaller flags one document too many.
    assert flagged(scores, math.nextafter(threshold, -math.inf)) > allowed


def test_threshold_rule_takes_the_stricter_set() -> None:
    val = [i / 100 for i in range(100)]  # 2 of 100 may be flagged -> threshold 0.97
    dev = [i / 50 for i in range(50)]  # 1 of 50 may be flagged -> threshold 0.96
    rule = threshold_rule({"val_negatives": val, "dev_real": dev})
    assert rule.value == 0.97
    assert rule.binding == ("val_negatives",)
    by_name = {s.name: s for s in rule.sets}
    assert by_name["val_negatives"].flagged == 2
    assert by_name["dev_real"].flagged == 1
    assert by_name["dev_real"].own_threshold == 0.96


@pytest.mark.parametrize("seed", range(20))
def test_threshold_rule_is_the_smallest_threshold_for_all_sets(seed: int) -> None:
    rng = random.Random(seed)
    sets = {
        name: [round(rng.random(), 3) for _ in range(rng.randint(1, 300))]
        for name in ("a", "b", "c")
    }
    rule = threshold_rule(sets)
    for scores in sets.values():
        assert flagged(scores, rule.value) <= allowed_flags(len(scores))
    lower = math.nextafter(rule.value, -math.inf)
    assert any(flagged(s, lower) > allowed_flags(len(s)) for s in sets.values())


def test_threshold_rule_with_saturated_scores_flags_nothing() -> None:
    rule = threshold_rule({"a": [1.0] * 10 + [0.2] * 90})
    assert rule.value == 1.0
    assert rule.sets[0].flagged == 0


@pytest.mark.parametrize(
    ("k", "n", "low", "high"),
    # The P0 report's intervals (docs/reports/P0.md section 5).
    [(510, 655, 0.745, 0.809), (92, 95, 0.911, 0.989), (11, 12, 0.646, 0.985)],
)
def test_wilson_matches_the_p0_report(k: int, n: int, low: float, high: float) -> None:
    lo, hi = wilson(k, n)
    assert (round(lo, 3), round(hi, 3)) == (low, high)


def test_wilson_bounds() -> None:
    assert wilson(0, 10)[0] == 0.0
    assert wilson(10, 10)[1] == 1.0
    with pytest.raises(ValueError):
        wilson(3, 2)


def test_quantile_interpolates() -> None:
    assert quantile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert quantile([1.0, 2.0, 3.0], 0.0) == 1.0
    assert quantile([1.0, 2.0, 3.0], 1.0) == 3.0


def test_bootstrap_is_reproducible_and_brackets_the_estimate() -> None:
    rng = random.Random(1)
    positives = [rng.gauss(1.0, 1.0) for _ in range(60)]
    negatives = [rng.gauss(0.0, 1.0) for _ in range(80)]
    first = bootstrap_auroc(positives, negatives, resamples=500)
    assert first == bootstrap_auroc(positives, negatives, resamples=500)
    assert first[0] < auroc(positives, negatives) < first[1]


@pytest.mark.parametrize(
    ("b", "c", "p"),
    [(0, 0, 1.0), (5, 5, 1.0), (10, 0, 2 / 1024), (0, 10, 2 / 1024), (3, 1, 0.625)],
)
def test_mcnemar_exact(b: int, c: int, p: float) -> None:
    assert mcnemar_exact(b, c) == pytest.approx(p)
