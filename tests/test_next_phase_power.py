"""The numbers behind the P1f plan: from committed scores, without the long simulations."""

from __future__ import annotations

import json
import random
from fractions import Fraction

import pytest

from eval import next_phase_power as power
from eval.external_compare import Unit
from training.metrics import set_threshold


def test_the_threshold_is_the_one_of_d003() -> None:
    rng = random.Random(3)
    for n in (50, 632, 2632):
        scores = [round(rng.random(), 2) for _ in range(n)]
        for rate in (Fraction(1, 100), Fraction(2, 100)):
            assert power.threshold_of(list(scores), rate) == set_threshold(scores, rate)


def test_the_same_share_of_the_gap_never_asks_for_more_than_1() -> None:
    share = 0.01 / (1 - 0.9311)
    assert power.shrunk(0.9311, share) == pytest.approx(0.9411)
    for g in (0.5, 0.95, 0.999, 1.0):
        assert g <= power.shrunk(g, share) <= 1


def test_differences_are_drawn_at_the_size_asked_for() -> None:
    attacks = [Unit(f"a{i}", "x", f"a{i}") for i in range(50)]
    benign = [Unit(f"b{i}", "y", f"b{i}") for i in range(300)]
    low = {u.id: i / 1000 for i, u in enumerate(benign)}
    first = low | {u.id: 0.9 for u in attacks}
    second = low | {u.id: 0.9 if i % 2 else 0.0 for i, u in enumerate(attacks)}
    found = power.differences(first, second, attacks, 200, [(benign, 400), (benign, 0)], 100)
    assert set(found) == {"1%", "2%"} and len(found["1%"]) == 100
    assert 0.45 < sum(found["1%"]) / 100 < 0.55
    assert sum(power.moved(found["1%"], 0.1)) / 100 == pytest.approx(0.1)


def test_the_committed_numbers_that_need_no_simulation() -> None:
    committed = json.loads(power.RESULTS.read_text(encoding="utf-8"))
    for name in ("english_benign", "k3", "k4"):
        assert json.loads(json.dumps(getattr(power, name)())) == committed[name]
    everything = committed["english_benign"]["subsets"]["all, as decided (D-024)"]["1%"]
    assert everything[power.CANDIDATE] - everything["guard_base"] == -5
    sizes = {(g["attacks"], g["benign"]) for g in committed["chinese_yardstick"]["grid"]}
    assert sizes == {(n, m) for n in power.YARDSTICK_ATTACKS for m in power.YARDSTICK_BENIGN}
