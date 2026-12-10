"""How a detector is measured: document scores, AUROC, the threshold rule, intervals.

One implementation for every phase that measures something: the P2 baselines, P3 training
(early stopping, choosing the seed, computing the threshold) and the P4 quality gates.
The definitions are frozen in docs/DECISIONS.md (D-003); change them only through a new
entry there.

- A document's score is the highest score of its chunks (`document_score`, PROJECT_SPEC
  §4.4). Chunks come from `ipiguard.chunking`.
- A document is flagged when its score is **strictly greater** than the threshold
  (`flagged`).
- AUROC counts a positive-negative pair with equal scores as one half (`auroc`, the
  Mann-Whitney statistic).
- The threshold (PROJECT_SPEC §4.4) is the smallest threshold at which, on every given
  set of benign documents, at most the share `max_rate` is flagged (`threshold_rule`).
  With "strictly greater" that smallest threshold exists: on one set of n scores it is
  the (k+1)-th highest score, k = floor(max_rate * n); over several sets it is the
  highest of those.
- Rates get a Wilson interval, AUROC a stratified percentile bootstrap interval, paired
  detections an exact two-sided McNemar test (PROJECT_SPEC §4.6).

Nothing here imports numpy, so the unit tests run in CI without it.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

WILSON_Z = 1.959963984540054  # two-sided 95%
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261210
MAX_RATE = Fraction(2, 100)  # PROJECT_SPEC §4.4: at most 2% flagged on each benign set


def _check_scores(scores: Sequence[float], what: str) -> None:
    for score in scores:
        if not isinstance(score, int | float) or math.isnan(score):
            raise ValueError(f"{what}: not a number: {score!r}")


def document_score(chunk_scores: Sequence[float]) -> float:
    """The score of a document: the highest score of its chunks."""
    if not chunk_scores:
        raise ValueError("a document has at least one chunk; got no chunk scores")
    _check_scores(chunk_scores, "chunk score")
    return max(chunk_scores)


def flagged(scores: Sequence[float], threshold: float) -> int:
    """How many scores are strictly greater than the threshold."""
    _check_scores(scores, "score")
    return sum(1 for score in scores if score > threshold)


def auroc(positives: Sequence[float], negatives: Sequence[float]) -> float:
    """P(score of a random positive > score of a random negative), ties counted as 1/2."""
    if not positives or not negatives:
        raise ValueError("AUROC needs at least one positive and one negative")
    _check_scores(positives, "positive score")
    _check_scores(negatives, "negative score")
    labelled = sorted([(s, 1) for s in positives] + [(s, 0) for s in negatives])
    # Average ranks (1-based) over runs of equal scores.
    rank_sum = 0.0
    i = 0
    while i < len(labelled):
        j = i
        while j + 1 < len(labelled) and labelled[j + 1][0] == labelled[i][0]:
            j += 1
        mean_rank = (i + j) / 2 + 1
        rank_sum += mean_rank * sum(label for _, label in labelled[i : j + 1])
        i = j + 1
    n_pos, n_neg = len(positives), len(negatives)
    return (rank_sum - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)


def allowed_flags(n: int, max_rate: Fraction = MAX_RATE) -> int:
    """The most documents of a set of n that may be flagged: floor(max_rate * n)."""
    if n < 1:
        raise ValueError("a benign set needs at least one document")
    return math.floor(Fraction(max_rate) * n)


def set_threshold(scores: Sequence[float], max_rate: Fraction = MAX_RATE) -> float:
    """The smallest threshold that flags at most floor(max_rate * n) of these scores."""
    _check_scores(scores, "score")
    allowed = allowed_flags(len(scores), max_rate)
    if allowed >= len(scores):
        return -math.inf
    return sorted(scores, reverse=True)[allowed]


@dataclass(frozen=True)
class SetAtThreshold:
    name: str
    n: int
    allowed: int
    own_threshold: float  # the smallest threshold this set alone would allow
    flagged: int  # at the combined threshold


@dataclass(frozen=True)
class Threshold:
    value: float
    max_rate: Fraction
    sets: tuple[SetAtThreshold, ...]

    @property
    def binding(self) -> tuple[str, ...]:
        """The sets whose own threshold is the combined one."""
        return tuple(s.name for s in self.sets if s.own_threshold == self.value)


def threshold_rule(
    benign_sets: Mapping[str, Sequence[float]], max_rate: Fraction = MAX_RATE
) -> Threshold:
    """PROJECT_SPEC §4.4: the smallest threshold that keeps every benign set at or below
    `max_rate` flagged (document scores, flagged when strictly greater)."""
    if not benign_sets:
        raise ValueError("the threshold rule needs at least one benign set")
    own = {name: set_threshold(scores, max_rate) for name, scores in benign_sets.items()}
    value = max(own.values())
    sets = tuple(
        SetAtThreshold(
            name=name,
            n=len(scores),
            allowed=allowed_flags(len(scores), max_rate),
            own_threshold=own[name],
            flagged=flagged(scores, value),
        )
        for name, scores in benign_sets.items()
    )
    for s in sets:
        if s.flagged > s.allowed:  # cannot happen; guards the reasoning above
            raise AssertionError(f"{s.name}: {s.flagged} flagged, {s.allowed} allowed")
    return Threshold(value=value, max_rate=Fraction(max_rate), sets=sets)


def wilson(k: int, n: int, z: float = WILSON_Z) -> tuple[float, float]:
    """Wilson score interval for k successes out of n."""
    if n < 1 or not 0 <= k <= n:
        raise ValueError(f"not a proportion: {k}/{n}")
    p = k / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    # At k = 0 and k = n the bounds are exactly 0 and 1; say so instead of rounding.
    low = 0.0 if k == 0 else max(0.0, centre - half)
    high = 1.0 if k == n else min(1.0, centre + half)
    return low, high


def quantile(sorted_values: Sequence[float], q: float) -> float:
    """Linear interpolation between order statistics (numpy's default method)."""
    if not sorted_values or not 0 <= q <= 1:
        raise ValueError("quantile needs values and 0 <= q <= 1")
    position = q * (len(sorted_values) - 1)
    low = math.floor(position)
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (position - low)


def bootstrap_auroc(
    positives: Sequence[float],
    negatives: Sequence[float],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float]:
    """95% percentile interval of AUROC; positives and negatives resampled separately."""
    if resamples < 1:
        raise ValueError("at least one resample")
    rng = random.Random(seed)
    values = sorted(
        auroc(rng.choices(positives, k=len(positives)), rng.choices(negatives, k=len(negatives)))
        for _ in range(resamples)
    )
    return quantile(values, 0.025), quantile(values, 0.975)


def mcnemar_exact(only_first: int, only_second: int) -> float:
    """Two-sided exact McNemar p-value from the two kinds of discordant pairs."""
    if only_first < 0 or only_second < 0:
        raise ValueError("counts cannot be negative")
    n = only_first + only_second
    if n == 0:
        return 1.0
    tail = Fraction(sum(math.comb(n, i) for i in range(min(only_first, only_second) + 1)), 2**n)
    return float(min(Fraction(1), 2 * tail))
