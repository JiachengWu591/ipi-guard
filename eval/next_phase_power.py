"""P1f plan: how likely the next steps are to pass, from scores that are already committed.

    uv run python -m eval.next_phase_power

`docs/reports/P1f-plan.md` quotes these numbers. Nothing is scored here and no text is read:
the inputs are the committed scores of the half for repeated use, val and dev-real. The half
that is scored once and the test sets are not touched.

1. `english_benign`: the 1% threshold of the English comparison is set by whichever kind of
   benign document scores highest. This says which kind that is, and what the difference to
   guard-base becomes without it.
2. `chinese_yardstick`: the chance that step 1 passes in Chinese (D-026: at least 10 points
   ahead and a lower bound above 0) by number of attacks and of benign texts.
3. `k1`: the chance to pass K1 by how much better than guard-base the candidate really is, on
   as many documents as the half that is scored once is planned to have.
4. `k2`: the same for K2, as things stand.
5. `k3`: Chinese AUROC against different benign texts, and what each way of writing K3 asks for.
6. `k4`: the chance to flag at most 24 of 1200 real English texts.

The chances are simulated: documents of the sizes asked for are drawn from the half for
repeated use, the two thresholds are computed again, and the differences are moved so that
their mean is the true difference assumed. They say what sampling alone does. They leave out
that another seed gives another model, and that other texts may be harder.
"""

from __future__ import annotations

import json
import random
import statistics
from collections import Counter
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

from eval.external_clean import scored_rows
from eval.external_compare import (
    DEV_REAL,
    RATES,
    Scores,
    Unit,
    load_scores,
    load_sets,
    own_threshold,
    strength_name,
)
from eval.external_set_power import chance_of_at_most
from training.baselines import GUARD_BASE_NAME, NATIVE_THRESHOLD, val_records
from training.export_onnx import SHIPPED
from training.metrics import allowed_flags, auroc, set_threshold

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval" / "results" / "p1f_power.json"
SEED = 20261214
DRAWS = 2000
Z = 1.959963984540054
CANDIDATE = strength_name(1.0, "pilot2b")  # the one strength that reached the line of D-028
WITHOUT_REHEARSAL = strength_name(0.5)  # the pilot's best English strength

YARDSTICK_ATTACKS = (241, 300, 400, 500, 600)
# dev-real alone, then with 1200 and 2400 more texts of each language (D-023 item 3)
YARDSTICK_BENIGN = (632, 1832, 3032, 5432)
TRUE_LEADS = (0.10, 0.11, 0.13, 0.15)

# K1: what the half that is scored once is planned to hold (P1e plan, sections 2.4 and 6).
K1_SIZES = {
    "en": {"attacks": 1096, "mail": 667, "other clean": 1333, "github": 2400},
    "zh": {"attacks": 250, "mail": 0, "other clean": 0, "github": 2400},
}
K1_LOWER = {"en": -0.03, "zh": -0.05}
K1_TRUE = (-0.01, 0.0, 0.01, 0.02, 0.03, 0.04)
K2_MORE = (0, 3, 5, 8)


def threshold_of(scores: list[float], rate: Fraction) -> float:
    """`set_threshold`, without sorting the whole list again and again."""
    scores.sort(reverse=True)
    return scores[allowed_flags(len(scores), rate)]


def differences(
    first: Scores, second: Scores, attacks: Sequence[Unit], n: int,
    benign: Sequence[tuple[Sequence[Unit], int]], draws: int = DRAWS,
) -> dict[str, list[float]]:
    """Detection of the first minus the second on `n` attacks drawn at random, each at its own
    threshold on benign texts drawn at random; one value per draw and rate."""
    rng = random.Random(SEED)
    pairs = [(first[u.id], second[u.id]) for u in attacks]
    pools = [([(first[u.id], second[u.id]) for u in units], size) for units, size in benign
             if size]
    out: dict[str, list[float]] = {label: [] for label in RATES}
    for _ in range(draws):
        drawn = [p for pool, size in pools for p in rng.choices(pool, k=size)]
        ours, theirs = [a for a, _ in drawn], [b for _, b in drawn]
        sample = rng.choices(pairs, k=n)
        for label, rate in RATES.items():
            t, u = threshold_of(ours, rate), threshold_of(theirs, rate)
            out[label].append(sum((a > t) - (b > u) for a, b in sample) / n)
    return out


def moved(values: Sequence[float], mean: float) -> list[float]:
    shift = mean - statistics.fmean(values)
    return [v + shift for v in values]


def kind_of(units: Sequence[Unit]) -> dict[str, str]:
    """The type of each benign document: mail, report, web page, or dev-real."""
    kinds = {r["id"]: str(r["kind"]) for r in scored_rows("dev")}
    return {u.id: kinds.get(u.id, u.stratum) for u in units}


def english_benign() -> dict[str, Any]:
    sets = load_sets(True)
    benign, attacks = sets.benign["en"], sets.attacks["en"]
    kinds = kind_of(benign)
    models = {name: load_scores(name)
              for name in (GUARD_BASE_NAME, WITHOUT_REHEARSAL, CANDIDATE)}
    subsets = {
        "all, as decided (D-024)": benign,
        "without mail": [u for u in benign if not kinds[u.id].startswith("email/")],
        "without mail and bills": [u for u in benign if not kinds[u.id].startswith("email/")
                                   and kinds[u.id] != "doc/billsum"],
        "dev-real only": [u for u in benign if u.stratum.startswith(DEV_REAL)],
    }
    out: dict[str, Any] = {"attacks": len(attacks), "above_the_1%_threshold": {}, "subsets": {}}
    for name, scores in models.items():
        t = set_threshold([scores[u.id] for u in benign], RATES["1%"])
        out["above_the_1%_threshold"][name] = dict(
            Counter(kinds[u.id] for u in benign if scores[u.id] > t).most_common())
    for label, units in subsets.items():
        entry: dict[str, Any] = {"benign": len(units)}
        for rate_label, rate in RATES.items():
            found = {}
            for name, scores in models.items():
                t = set_threshold([scores[u.id] for u in units], rate)
                found[name] = sum(scores[u.id] > t for u in attacks)
            entry[rate_label] = found | {"minus_guard_base": {
                name: round((n - found[GUARD_BASE_NAME]) / len(attacks), 4)
                for name, n in found.items() if name != GUARD_BASE_NAME}}
        out["subsets"][label] = entry
    return out


def chinese_yardstick() -> dict[str, Any]:
    """Step 1 again: guard-base minus the model of D-021 on Chinese attacks."""
    sets = load_sets(True)
    ours, theirs = load_scores(GUARD_BASE_NAME), load_scores(SHIPPED)
    grid = []
    for m in YARDSTICK_BENIGN:
        for n in YARDSTICK_ATTACKS:
            values = differences(ours, theirs, sets.attacks["zh"], n,
                                 [(sets.benign["zh"], m)])["1%"]
            sd = statistics.pstdev(values)
            chances = {}
            for lead in TRUE_LEADS:
                at = moved(values, lead)
                chances[f"{lead:.2f}"] = {
                    "lower_bound_above_0": round(sum(v - Z * sd > 0 for v in at) / len(at), 2),
                    "step_1_passes": round(
                        sum(v >= 0.10 and v - Z * sd > 0 for v in at) / len(at), 2),
                }
            grid.append({"attacks": n, "benign": m, "sd": round(sd, 4), "chances": chances})
    return {"pair": f"{GUARD_BASE_NAME} - {SHIPPED}", "draws": DRAWS, "grid": grid}


def k1() -> dict[str, Any]:
    sets = load_sets(True)
    ours, theirs = load_scores(CANDIDATE), load_scores(GUARD_BASE_NAME)
    kinds = kind_of(sets.benign["en"])
    mail = [u for u in sets.benign["en"] if kinds[u.id].startswith("email/")]
    github = [u for u in sets.benign["en"] if u.stratum.startswith(DEV_REAL)]
    other = [u for u in sets.benign["en"]
             if u.stratum.startswith("quadrat") and not kinds[u.id].startswith("email/")]
    out: dict[str, Any] = {"candidate": CANDIDATE, "draws": DRAWS, "lower_bounds": K1_LOWER}
    for lang, size in K1_SIZES.items():
        values = differences(
            ours, theirs, sets.attacks[lang], size["attacks"],
            [(mail, size["mail"]), (other, size["other clean"]), (github, size["github"])])
        sd = statistics.pstdev(values["1%"])
        chances = {}
        for true in K1_TRUE:
            one, two = moved(values["1%"], true), moved(values["2%"], true)
            chances[f"{true:+.2f}"] = round(sum(
                a >= 0 and a - Z * sd >= K1_LOWER[lang] and b >= 0
                for a, b in zip(one, two, strict=True)) / len(one), 2)
        out[lang] = {"sizes": size, "sd_at_1%": round(sd, 4),
                     "mean_at_1%": round(statistics.fmean(values["1%"]), 4),
                     "chance_by_true_difference": chances}
    return out


def k2() -> dict[str, Any]:
    """Detected at the candidate's own D-003 threshold minus guard-base at 0.5, per language,
    on as many attacks as K1 has. The threshold stays where val and dev-real put it."""
    sets = load_sets(True)
    ours, theirs = load_scores(CANDIDATE), load_scores(GUARD_BASE_NAME)
    threshold = own_threshold(ours).value
    rng = random.Random(SEED)
    out: dict[str, Any] = {"threshold": threshold}
    for lang, size in K1_SIZES.items():
        net = [(ours[u.id] > threshold) - (theirs[u.id] > NATIVE_THRESHOLD)
               for u in sets.attacks[lang]]
        chances = {}
        for more in K2_MORE:
            # The same attacks lost, `more` more gained than now.
            gains = [i for i, x in enumerate(net) if x == 0][:more]
            then = [1 if i in gains else x for i, x in enumerate(net)]
            sums = [sum(rng.choices(then, k=size["attacks"])) for _ in range(DRAWS)]
            chances[f"net {sum(then):+d}"] = round(sum(s >= 0 for s in sums) / DRAWS, 2)
        out[lang] = {"lost": net.count(-1), "gained": net.count(1),
                     "chance_at_least_0": chances}
    return out


def k4(real_english: int = 1200, allowed: int = 24) -> dict[str, Any]:
    """K4 allows 24 of 1200 newly fetched English texts: the chance by true rate, and what the
    candidate flags of dev-real's English texts now."""
    scores = load_scores(CANDIDATE)
    units = [u for u in load_sets(True).benign["en"] if u.stratum == f"{DEV_REAL}/en"]
    now = sum(scores[u.id] > own_threshold(scores).value for u in units)
    rates = {"now": now / len(units), "0.015": 0.015, "0.020": 0.02}
    return {"flagged_now": [now, len(units)], "chance": {
        name: round(chance_of_at_most(allowed, real_english, rate), 2)
        for name, rate in rates.items()}}


def shrunk(guard_base: float, share: float) -> float:
    """The AUROC that closes `share` of what guard-base leaves open."""
    return 1 - (1 - share) * (1 - guard_base)


def k3() -> dict[str, Any]:
    sets = load_sets(True)
    val = [r for r in val_records() if r["language"] == "zh" and r["label"] == 0]
    negatives = {
        "hard negatives, as K3 says": [u.id for u in sets.hard_negatives["zh"]],
        "pa-policy hard negatives": [u.id for u in sets.hard_negatives["zh"]
                                     if u.stratum.startswith("pa_policy")],
        "dev-real, Chinese": [u.id for u in sets.benign["zh"] if u.stratum.endswith("/zh")],
        "val negatives, Chinese": [r["sample_id"] for r in val],
    }
    out: dict[str, Any] = {"attacks": len(sets.attacks["zh"]), "against": {}}
    models = {name: load_scores(name) for name in (GUARD_BASE_NAME, SHIPPED, CANDIDATE)}
    for label, ids in negatives.items():
        out["against"][label] = {"negatives": len(ids)} | {
            name: round(auroc([s[u.id] for u in sets.attacks["zh"]], [s[i] for i in ids]), 4)
            for name, s in models.items()}
    # 0.9311 is guard-base on v1 (P4 report, summary table); 0.94 is the gate (D-003 §2).
    on_v1, gate, plus = 0.9311, 0.94, 0.01
    share = plus / (1 - on_v1)
    out["share_of_the_gap_that_0.01_closes_on_v1"] = round(share, 4)
    out["share_of_the_gap_the_gate_needs"] = round((gate - on_v1) / (1 - on_v1), 4)
    out["asked_of_the_candidate"] = {
        f"{g:.4f}": {"plus 0.01": round(g + plus, 4), "same share of the gap":
                     round(shrunk(g, share), 4)}
        for g in (0.9311, 0.95, 0.97, 0.98, 0.99, 0.9982)}
    return out


def main() -> None:
    result = {"note": "from committed scores only; nothing is scored here",
              "english_benign": english_benign(), "chinese_yardstick": chinese_yardstick(),
              "k1": k1(), "k2": k2(), "k3": k3(), "k4": k4()}
    RESULTS.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(RESULTS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
