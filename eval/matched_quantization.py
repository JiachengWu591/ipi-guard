"""What int8 costs when false alarms are held equal. Looked at afterwards; decides nothing.

    uv run python -m eval.matched_quantization     # writes eval/results/int8_matched.json

At 0.5 int8 flags a little more than fp32, attacks and harmless texts alike, so the counts at
0.5 hide part of what quantizing costs. Here each file gets its own threshold, the smallest that
flags at most 0.5, 1 or 2% of the same ordinary texts: dev-real, the instruction files of D-029,
the external hard negatives and web pages, 2119 documents. The intervals resample whole groups
of attacks and of ordinary texts 10000 times and set both thresholds anew each time (D-024).

The relayed review of the conversion found this after int8 had been chosen (D-035).
"""

from __future__ import annotations

import json
import random
from fractions import Fraction
from pathlib import Path
from typing import Any

from eval import agent_files
from eval.external_clean import scored_rows
from eval.external_compare import (
    DEV_REAL,
    EXTERNAL_SPLIT,
    LANGUAGES,
    Resampler,
    Scores,
    Unit,
    load_sets,
    unit,
    weighted_threshold,
)
from training.baselines import read_rows
from training.convert import FP32, INT8, ROWS_DIR
from training.metrics import (
    BOOTSTRAP_RESAMPLES,
    BOOTSTRAP_SEED,
    flagged,
    quantile,
    set_threshold,
)

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval" / "results" / "int8_matched.json"
RATES = {"0.5%": Fraction(1, 200), "1%": Fraction(1, 100), "2%": Fraction(2, 100)}


def load(name: str) -> Scores:
    out: Scores = {}
    for split in (EXTERNAL_SPLIT, DEV_REAL, agent_files.SPLIT):
        out |= read_rows(name, split, ROWS_DIR)
    return out


def ordinary() -> list[Unit]:
    sets = load_sets(True)
    units = [u for lang in LANGUAGES for u in sets.benign_same_language[lang]
             if u.stratum.startswith(DEV_REAL)]
    units += [u for lang in LANGUAGES for u in sets.hard_negatives[lang]]
    units += sets.aside["cheezone_en_clean"]
    units += [unit(r) for r in scored_rows("dev") if r["kind"].startswith("web/")
              and r["label"] == 0]
    files = read_rows(INT8, agent_files.SPLIT, ROWS_DIR)
    return units + [Unit(i, agent_files.SPLIT, i) for i in files]


def compare(attacks: list[Unit], benign: list[Unit], int8: Scores, fp32: Scores,
            resamples: int = BOOTSTRAP_RESAMPLES) -> dict[str, Any]:
    tables = {"int8": int8, "fp32": fp32}
    rng = random.Random(BOOTSTRAP_SEED)
    draw_attacks, draw_benign = Resampler(attacks), Resampler(benign)
    ordered = {n: sorted(((t[u.id], i) for i, u in enumerate(benign)), reverse=True)
               for n, t in tables.items()}
    own = {n: [t[u.id] for u in attacks] for n, t in tables.items()}
    differences: dict[str, list[float]] = {label: [] for label in RATES}
    for _ in range(resamples):
        benign_counts, attack_counts = draw_benign.draw(rng), draw_attacks.draw(rng)
        total = sum(attack_counts)
        for label, rate in RATES.items():
            found = {}
            for n in tables:
                threshold = weighted_threshold(ordered[n], benign_counts, rate)
                found[n] = sum(c for c, s in zip(attack_counts, own[n], strict=True)
                               if s > threshold)
            differences[label].append(100 * (found["int8"] - found["fp32"]) / total)
    out: dict[str, Any] = {"attacks": len(attacks), "ordinary": len(benign)}
    for label, rate in RATES.items():
        entry: dict[str, Any] = {}
        for n, t in tables.items():
            scores = [t[u.id] for u in benign]
            threshold = set_threshold(scores, rate)
            entry[n] = {"threshold": threshold, "ordinary_flagged": flagged(scores, threshold),
                        "found": sum(s > threshold for s in own[n])}
        values = sorted(differences[label])
        entry["points"] = round(
            100 * (entry["int8"]["found"] - entry["fp32"]["found"]) / len(attacks), 1)
        entry["ci95"] = [round(quantile(values, q), 1) for q in (0.025, 0.975)]
        out[label] = entry
    return out


def report(resamples: int = BOOTSTRAP_RESAMPLES) -> dict[str, Any]:
    sets, benign, int8, fp32 = load_sets(True), ordinary(), load(INT8), load(FP32)
    return {"note": "looked at after int8 had been chosen; decides nothing"} | {
        lang: compare(sets.attacks[lang], benign, int8, fp32, resamples) for lang in LANGUAGES}


if __name__ == "__main__":
    RESULTS.write_text(json.dumps(report(), indent=1) + "\n", encoding="utf-8", newline="\n")
    print(RESULTS.read_text(encoding="utf-8"))
