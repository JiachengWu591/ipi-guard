"""eval/external_set_power.py: the arithmetic, and the committed numbers. Offline."""

from __future__ import annotations

import json
import math

import pytest

from eval import external_set_power as power


def test_attacks_needed_gives_the_half_width_asked_for() -> None:
    for share in power.SHARES:
        for half_width in power.HALF_WIDTHS:
            n = power.attacks_needed(share, half_width)
            assert power.Z * math.sqrt(share / n) <= half_width
            assert power.Z * math.sqrt(share / (n - 1)) > half_width
    with pytest.raises(ValueError, match="share"):
        power.attacks_needed(0.0, 0.05)


def test_chance_of_at_most_is_a_binomial_tail() -> None:
    assert power.chance_of_at_most(1, 3, 0.5) == pytest.approx(0.5)
    assert power.chance_of_at_most(3, 3, 0.2) == pytest.approx(1.0)
    with pytest.raises(ValueError, match="binomial"):
        power.chance_of_at_most(4, 3, 0.5)


def test_the_committed_numbers_can_be_rebuilt() -> None:
    saved = json.loads(power.RESULTS.read_text(encoding="utf-8"))
    quick = json.loads(json.dumps(power.quick()))
    assert {k: saved[k] for k in quick} == quick
    assert set(saved) == {*quick, "noise"}


def test_noise_is_repeatable() -> None:
    assert power.noise(resamples=5) == power.noise(resamples=5)
