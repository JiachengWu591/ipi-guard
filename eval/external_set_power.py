"""P1e: how large an external validation set has to be, and what val already says.

    uv run python -m eval.external_set_power

The plan `docs/reports/P1e-plan.md` compares models on attacks other people wrote, at the same
false-positive rate. This script gives the numbers the plan quotes. It reads only committed
rows of val and dev-real (P2 and P4) and needs no model. No test set is read (CLAUDE.md).

1. `matched`: guard-base and this project's int8 model (D-021) on the 408 val attacks, with
   each threshold set so that 1% (or 2%) of the real text in dev-real is flagged. P2 and P4
   compared them at the threshold of D-003 §5, where the two are held back by different
   sets.
2. `noise`: the standard deviation of the difference between the two models in (1), when the
   benign texts, the attacks, or both are drawn again. Attacks are drawn one by one, and
   intent by intent: wordings of one intent are not independent.
3. `attacks_needed`: independent attacks for a 95% interval of a given half-width on the
   difference between two models, by the share of attacks only one of them detects.
4. `gate_chance`: the chance of passing the "at most 67 of 2254" gate (D-003 §2) by true
   false-positive rate, if documents were independent.

Output: `eval/results/p1e_external_set_power.json`.
"""

from __future__ import annotations

import json
import math
import random
import statistics
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

from training.baselines import GUARD_BASE_NAME, ROWS_DIR, read_rows
from training.build_data import BUILD_DIR, iter_documents
from training.metrics import mcnemar_exact, set_threshold

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval" / "results" / "p1e_external_set_power.json"
P4_ROWS = ROOT / "eval" / "rows" / "p4"
MODELS = {"guard_base": (GUARD_BASE_NAME, ROWS_DIR), "d021": ("onnx_int8_d021", P4_ROWS)}

RATES = {"1%": Fraction(1, 100), "2%": Fraction(2, 100)}
BENIGN_SIZES = (300, 600, 1200, 2000, 4000)
RESAMPLES = 1000
SEED = 20261212
Z = 1.959963984540054
SHARES = (0.10, 0.20, 0.30)  # of the attacks, detected by exactly one of two models
HALF_WIDTHS = (0.03, 0.05, 0.08)
GATE_DOCUMENTS, GATE_ALLOWED = 2254, 67  # the extended real English set, D-003 §2
TRUE_RATES = (0.020, 0.025, 0.027, 0.030)

Scores = dict[str, float]


def load() -> tuple[dict[str, tuple[Scores, Scores]], dict[str, dict[str, Any]]]:
    """Per model its val and dev-real scores; and what val says about each document."""
    scores = {
        name: (read_rows(rows, "val", where), read_rows(rows, "dev_real", where))
        for name, (rows, where) in MODELS.items()
    }
    val = {r["sample_id"]: r for r in iter_documents("val", BUILD_DIR)}
    return scores, val


def difference(
    scores: dict[str, tuple[Scores, Scores]],
    attacks: Sequence[str],
    benign: Sequence[str],
    rate: Fraction,
) -> float:
    """Detection of D-021 minus detection of guard-base at the same false-positive rate."""
    found = {}
    for name, (val, dev) in scores.items():
        threshold = set_threshold([dev[k] for k in benign], rate)
        found[name] = sum(val[k] > threshold for k in attacks)
    return (found["d021"] - found["guard_base"]) / len(attacks)


def matched() -> dict[str, Any]:
    scores, val = load()
    attacks = [k for k, r in val.items() if r["label"] == 1]
    negatives = [k for k, r in val.items() if r["label"] == 0]
    out: dict[str, Any] = {"val_attacks": len(attacks), "val_negatives": len(negatives)}
    for label, rate in RATES.items():
        entry: dict[str, Any] = {}
        hits = {}
        for name, (own, dev) in scores.items():
            threshold = set_threshold(list(dev.values()), rate)
            hits[name] = {k for k in attacks if own[k] > threshold}
            entry[name] = {
                "threshold": threshold,
                "detected": len(hits[name]),
                "val_false_positives": sum(own[k] > threshold for k in negatives),
                "dev_real_false_positives": sum(s > threshold for s in dev.values()),
            }
        only_ours = len(hits["d021"] - hits["guard_base"])
        only_theirs = len(hits["guard_base"] - hits["d021"])
        entry |= {"only_d021": only_ours, "only_guard_base": only_theirs,
                  "mcnemar_p": mcnemar_exact(only_ours, only_theirs)}
        out[label] = entry
    return out


def noise(resamples: int = RESAMPLES) -> dict[str, Any]:
    scores, val = load()
    attacks = [k for k, r in val.items() if r["label"] == 1]
    benign = sorted(scores["guard_base"][1])
    intents: dict[str, list[str]] = {}
    for k in attacks:
        intents.setdefault(val[k]["snippet_group"], []).append(k)
    rng = random.Random(SEED)
    rate = RATES["1%"]

    def spread(benign_n: int | None, how: str | None) -> float:
        values = []
        for _ in range(resamples):
            b = rng.choices(benign, k=benign_n) if benign_n else benign
            if how == "attack":
                a = rng.choices(attacks, k=len(attacks))
            elif how == "intent":
                a = [k for g in rng.choices(list(intents.values()), k=len(intents)) for k in g]
            else:
                a = attacks
            values.append(difference(scores, a, b, rate))
        return round(statistics.pstdev(values), 4)

    return {
        "rate": "1%",
        "attacks": len(attacks),
        "intents": len(intents),
        "resamples": resamples,
        "sd_from_benign_only": {str(n): spread(n, None) for n in BENIGN_SIZES},
        "sd_from_attacks_one_by_one": spread(None, "attack"),
        "sd_from_attacks_by_intent": spread(None, "intent"),
    }


def attacks_needed(share: float, half_width: float) -> int:
    """With no true difference the paired difference has variance share / n."""
    if not 0 < share <= 1 or half_width <= 0:
        raise ValueError("a share in (0, 1] and a positive half-width, please")
    return math.ceil(Z * Z * share / half_width**2)


def chance_of_at_most(allowed: int, n: int, rate: float) -> float:
    """P(X <= allowed) for a binomial count."""
    if not 0 < rate < 1 or not 0 <= allowed <= n:
        raise ValueError("not a binomial probability")
    log = [
        math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
        + k * math.log(rate) + (n - k) * math.log1p(-rate)
        for k in range(allowed + 1)
    ]
    return min(1.0, math.fsum(math.exp(x) for x in log))


def quick() -> dict[str, Any]:
    """Everything but the resampling."""
    return {
        "matched": matched(),
        "attacks_needed": {
            f"{share:.2f}": {f"{h:.2f}": attacks_needed(share, h) for h in HALF_WIDTHS}
            for share in SHARES
        },
        "gate_chance": {
            f"{rate:.3f}": round(chance_of_at_most(GATE_ALLOWED, GATE_DOCUMENTS, rate), 3)
            for rate in TRUE_RATES
        },
    }


def main() -> None:
    out = quick() | {"noise": noise()}
    RESULTS.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(RESULTS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
