"""Comparing two detectors at the same false-positive rate (D-024, D-026), on made-up scores."""

from __future__ import annotations

import json
import random
from fractions import Fraction

import pytest

from eval import external_compare as compare
from eval.external_compare import Strength, Unit
from training.baselines import GUARD_BASE_NAME
from training.metrics import set_threshold

PAIR = [("a", "b")]


def units(stratum: str, n: int, per_group: int = 1) -> list[Unit]:
    return [Unit(f"{stratum}-{i}", stratum, f"{stratum}-g{i // per_group}") for i in range(n)]


def test_a_resample_keeps_the_groups_of_each_stratum_together() -> None:
    documents = [*units("x", 6, per_group=3), *units("y", 4)]
    rng = random.Random(1)
    for _ in range(50):
        counts = compare.Resampler(documents).draw(rng)
        assert counts[0] == counts[1] == counts[2] and counts[3] == counts[4] == counts[5]
        assert sum(counts[:6]) == 6 and sum(counts[6:]) == 4
    assert compare.Resampler(documents).draw(rng, times=0) == [1] * 10
    assert sum(compare.Resampler(documents).draw(rng, times=3)) == 30
    with pytest.raises(ValueError, match="nothing"):
        compare.Resampler([])


@pytest.mark.parametrize("rate", [Fraction(1, 100), Fraction(2, 100), Fraction(1, 3)])
def test_the_threshold_of_a_resample_is_the_one_of_d003(rate: Fraction) -> None:
    rng = random.Random(7)
    scores = [round(rng.random(), 2) for _ in range(120)]  # two digits: many equal scores
    ordered = sorted(((s, i) for i, s in enumerate(scores)), reverse=True)
    for _ in range(30):
        counts = [rng.choice((0, 1, 1, 2, 3)) for _ in scores]
        drawn = [s for s, c in zip(scores, counts, strict=True) for _ in range(c)]
        assert compare.weighted_threshold(ordered, counts, rate) == set_threshold(drawn, rate)


def made_up_scores() -> tuple[dict[str, dict[str, float]], list[Unit], list[Unit]]:
    """`a` detects every attack, `b` all but the first 20 of the 100 from pa-policy."""
    attacks = [*units("pa_policy/zh", 100), *units("cheezone/zh", 100)]
    benign = units("dev_real/zh", 200)
    low = {u.id: i / 1000 for i, u in enumerate(benign)}
    a = low | {u.id: 0.9 for u in attacks}
    b = a | {u.id: 0.1 for u in attacks[:20]}
    return {"a": a, "b": b}, attacks, benign


def test_detection_is_compared_at_each_models_own_threshold() -> None:
    models, attacks, benign = made_up_scores()
    result = compare.compare(models, PAIR, attacks, benign, resamples=300)
    at = result["1%"]
    assert at["models"]["a"]["benign_flagged"] == 2  # 1% of 200
    assert (at["models"]["a"]["detected"], at["models"]["b"]["detected"]) == (200, 180)
    pair = at["pairs"]["a - b"]
    assert (pair["only_first"], pair["only_second"], pair["difference"]) == (20, 0, 0.1)
    assert pair["net_by_source"] == {"cheezone/zh": 0, "pa_policy/zh": 20}
    low, high = pair["ci95"]
    assert 0.05 < low < 0.1 < high < 0.15
    again = compare.compare(models, PAIR, attacks, benign, resamples=300)
    assert again == result
    # A model that gives every score on another scale is the same detector.
    models["b"] = {k: s / 10 for k, s in models["b"].items()}
    assert compare.compare(models, PAIR, attacks, benign, 300)["1%"]["pairs"] == at["pairs"]


@pytest.mark.parametrize(("pa_policy", "cheezone", "expected"), [
    (2, -4, "opposite"), (-2, 4, "opposite"), (-5, 60, "opposite"),
    (1, -60, "unclear"), (-1, 60, "unclear"), (0, 0, "unclear"),
    (9, -3, "unclear"), (9, 3, "unclear"), (2, 4, "same"), (-2, -4, "same"),
])
def test_direction(pa_policy: int, cheezone: int, expected: str) -> None:
    assert compare.direction(pa_policy, cheezone) == expected


def test_step_1_needs_ten_points_and_a_lower_bound_above_zero_in_both_languages() -> None:
    enough = (Fraction(1, 10), 0.01)
    assert compare.step1_passes({"zh": enough, "en": enough})
    for weak in ((Fraction(99, 1000), 0.01), (Fraction(3, 10), 0.0)):
        assert not compare.step1_passes({"zh": enough, "en": weak})
        assert not compare.step1_passes({"zh": weak, "en": enough})
    with pytest.raises(ValueError, match="both languages"):
        compare.step1_passes({"zh": enough})


def test_step_1_stops_when_the_two_sets_or_the_two_sources_disagree() -> None:
    assert compare.step1_outcome(True, True, "same") == "passed"
    assert compare.step1_outcome(True, True, "unclear") == "passed"
    assert "opposite" in compare.step1_outcome(True, True, "opposite")
    assert "disagree" in compare.step1_outcome(True, False, "same")
    assert "disagree" in compare.step1_outcome(False, True, "same")
    assert compare.step1_outcome(False, False, "same") == "stop: not passed"


def strength(zh: int, en: int, own_zh: int = 0, own_en: int = 0, way: str = "same") -> Strength:
    return Strength({"zh": Fraction(zh, 100), "en": Fraction(en, 100)},
                    {"zh": own_zh, "en": own_en}, way)


def test_step_2_outcomes() -> None:
    good, lost_threshold = strength(-3, 5), strength(0, 0, own_en=-1)
    middle, far = strength(-5, 2), strength(-8, 2)
    assert good.reached and not good.far_behind
    assert not lost_threshold.reached and not middle.reached and not middle.far_behind
    assert far.far_behind and strength(10, -9).far_behind
    assert compare.step2_outcome([far, far, good]) == "worth going on"
    opposite = strength(0, 0, way="opposite")
    assert not opposite.reached
    assert "opposite" in compare.step2_outcome([opposite, middle, far])
    assert compare.step2_outcome([opposite, good]) == "worth going on"
    assert compare.step2_outcome([far, far]).startswith("stop: far behind")
    assert compare.step2_outcome([far, middle]).startswith("in between")
    assert compare.step2_outcome([lost_threshold]).startswith("in between")


def test_step_2b_has_no_middle_ground() -> None:
    """D-028: the rule of step 2, but anything short of it ends route A."""
    good, middle, far = strength(-3, 5), strength(-5, 2), strength(-8, 2)
    opposite = strength(0, 0, way="opposite")
    assert compare.step2b_outcome(compare.step2_outcome([good, far])) == "worth going on"
    for short in ([middle, far], [far, far], [opposite, far]):
        assert compare.step2b_outcome(compare.step2_outcome(short)).startswith("route A stops")


def test_the_sets_hold_what_the_decision_says() -> None:
    """D-026: 241 or 426 Chinese attacks, 937 English ones, everything else the same."""
    cleaned, uncleaned = compare.load_sets(True), compare.load_sets(False)
    assert (len(cleaned.attacks["zh"]), len(uncleaned.attacks["zh"])) == (241, 426)
    assert len(cleaned.attacks["en"]) == 937
    assert {u.stratum for u in cleaned.attacks["en"]} == {"quadrat/en", "pa_policy/en"}
    assert (len(cleaned.benign["zh"]), len(cleaned.benign["en"])) == (632, 2632)
    assert cleaned.attacks["en"] == uncleaned.attacks["en"]
    assert cleaned.benign == uncleaned.benign
    assert cleaned.hard_negatives == uncleaned.hard_negatives
    assert {k: len(v) for k, v in cleaned.aside.items()} == {
        "cheezone_en_attacks": 486, "cheezone_en_clean": 134}


def test_the_noise_study_starts_from_the_interval_of_step_1() -> None:
    noise = json.loads(compare.NOISE.read_text(encoding="utf-8"))
    step1 = json.loads(compare.RESULTS["step1"].read_text(encoding="utf-8"))
    for rate in compare.RATES:
        pair = step1["cleaned"]["matched"]["zh"][rate]["pairs"][noise["pair"]]
        assert noise["ci95"]["both, as in step 1"][rate] == pair["ci95"]
    for entry in noise["quadrat_clean_flagged"].values():
        assert sum(n for _, n in entry["by_kind"].values()) == 2000


@pytest.mark.parametrize(("run", "step"), [("pilot", "step2"), ("pilot2b", "step2b")])
def test_what_sets_the_thresholds_of_the_pilot(run: str, step: str) -> None:
    if not compare.WHY[run].exists():
        pytest.skip(f"{step} has not been run")
    committed = json.loads(compare.WHY[run].read_text(encoding="utf-8"))
    assert compare.why(run) == committed
    step2 = json.loads(compare.RESULTS[step].read_text(encoding="utf-8"))
    for name, entry in committed["strengths"].items():
        for lang in compare.LANGUAGES:
            assert entry[lang]["gained"] - entry[lang]["lost"] == step2["strengths"][name][
                "detected_minus_guard_base_at_0.5"][lang]


def test_the_false_alarms_reported_for_each_strength() -> None:
    """guard-base at 0.5, as the report of step 1 has it (D-027)."""
    sets = compare.load_sets(True)
    scores = compare.load_scores(GUARD_BASE_NAME)
    found = compare.false_alarms(scores, {"0.5": 0.5}, sets)["0.5"]
    assert found["val_negatives"] == [109, 441]
    assert [sum(x) for x in zip(*found["val_negatives_by_kind"].values(), strict=True)] \
        == [109, 441]
    assert found["quadrat_clean_by_kind"]["email/enron"] == [205, 577]


@pytest.mark.parametrize("step", ["step1", "step2", "step2b"])
def test_the_committed_result_follows_from_the_committed_scores(
    step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Everything but the intervals, which take minutes, is computed again."""
    path = compare.RESULTS[step]
    if not path.exists():
        pytest.skip(f"{step} has not been run")
    committed = json.loads(path.read_text(encoding="utf-8"))

    def without_resampling(
        _models: object, pairs: list[tuple[str, str]], attacks: list[Unit],
        benign: list[Unit], _resamples: int = 0, _seed: int = 0,
    ) -> dict[str, dict[tuple[str, str], tuple[float, float]]]:
        for entries in (committed["cleaned"], committed.get("uncleaned")
                        or committed["uncleaned_for_reference"]):
            for part in entries.values():
                for found in part.values():
                    if (found["attacks"], found["benign"]) == (len(attacks), len(benign)):
                        return {rate: {
                            (a, b): tuple(found[rate]["pairs"][f"{a} - {b}"]["ci95"])
                            for a, b in pairs} for rate in compare.RATES}
        raise AssertionError("no committed interval for this comparison")

    monkeypatch.setattr(compare, "bootstrap", without_resampling)
    result = (compare.step1() if step == "step1"
              else compare.step2(run="pilot2b" if step == "step2b" else "pilot"))
    committed.pop("run_at_utc")
    assert json.loads(json.dumps(result)) == committed
