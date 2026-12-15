"""Steps 1 and 2 of P1e: two detectors on other people's attacks, at the same false-positive
rate (DECISIONS.md D-024, D-026).

    uv run python -m eval.external_compare step1    # guard-base against the model of D-021
    uv run python -m eval.external_compare step2    # the pilot's four strengths against guard-base
    uv run python -m eval.external_compare step2b   # the same for the run with rehearsal (D-028)
    uv run python -m eval.external_compare noise    # after step 1: where its interval comes from
    uv run python -m eval.external_compare why      # after step 2: what sets each threshold
    uv run python -m eval.external_compare why2b

Reads committed files only: the ids of the half for repeated use, the owner's marks, and the
scores `eval/external_scores.py` and `training/pilot.py` wrote. No text, no model, no test set.

How two detectors are compared (D-024):
- Each gets its own threshold from the same benign text: the smallest one that flags at most
  1% of it (`training.metrics.set_threshold`). Chinese attacks are read against all 632
  documents of dev-real, English ones against those and the 2000 clean documents of Quadrat.
  1% decides, 2% is reported, and so is a version aligned on benign text in the attacks' own
  language only.
- The interval of the difference comes from 10000 resamples. Within each source and language
  whole groups are drawn again, attacks and benign text alike, and the thresholds are computed
  again each time.
- Chinese attacks are pa-policy and the CheezOne attacks that survived the cleaning: 241. Step
  1 is repeated on the 426 from before the cleaning, and both have to reach the same answer.
- pa-policy is written by hand, CheezOne by a small Qwen model. `direction` says whether the
  two disagree on which detector is better; if they do, work stops and the owner is asked.

`noise` and `why` were written after the results of step 1 and step 2 were known. They decide
nothing.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from eval.external_clean import scored_rows
from training import metrics
from training.baselines import (
    GUARD_BASE_NAME,
    NATIVE_THRESHOLD,
    TFIDF_NAME,
    dev_real_records,
    read_rows,
    val_records,
)
from training.baselines import ROWS_DIR as P2_ROWS
from training.export_onnx import ROWS_DIR as P4_ROWS
from training.export_onnx import SHIPPED, SHIPPED_THRESHOLD
from training.metrics import (
    BOOTSTRAP_RESAMPLES,
    BOOTSTRAP_SEED,
    allowed_flags,
    flagged,
    mcnemar_exact,
    quantile,
    set_threshold,
    threshold_rule,
)

ROOT = Path(__file__).resolve().parents[1]
ROWS_DIR = ROOT / "eval" / "rows" / "p1e" / "external"
EXTERNAL_SPLIT = "external_dev"
RESULTS = {step: ROOT / "eval" / "results" / f"p1e_{step}.json"
           for step in ("step1", "step2", "step2b")}
NOISE = ROOT / "eval" / "results" / "p1e_step1_noise.json"
WHY = {run: ROOT / "eval" / "results" / f"p1e_{step}_why.json"
       for run, step in (("pilot", "step2"), ("pilot2b", "step2b"))}

RATES = {"1%": Fraction(1, 100), "2%": Fraction(2, 100)}
DECIDES = "1%"
LANGUAGES = ("zh", "en")
DEV_REAL = "dev_real"

# Step 1 (plan section 6): guard-base at least 10 points ahead, the lower bound above 0.
STEP1_LEAD = Fraction(10, 100)
# Step 2: at most 3 points behind goes on, 8 points behind is far too many.
STEP2_MAY_LOSE = Fraction(3, 100)
STEP2_FAR = Fraction(8, 100)
STRENGTHS = (0.25, 0.5, 0.75, 1.0)
# D-024: below these the sign of a net difference says nothing.
PA_POLICY_LINE, CHEEZONE_LINE = 2, 4

Scores = dict[str, float]


def strength_name(strength: float, run: str = "pilot") -> str:
    return f"{run}_{strength:.2f}"


@dataclass(frozen=True)
class Unit:
    """One document in a comparison, without its text."""

    id: str
    stratum: str  # source and language; resampling keeps the number of groups of each
    group: str


# --- the resampling ---------------------------------------------------------------------


class Resampler:
    """Draws whole groups again within each stratum; gives how often each document counts."""

    def __init__(self, units: Sequence[Unit]) -> None:
        if not units:
            raise ValueError("nothing to resample")
        self.size = len(units)
        strata: dict[str, dict[str, list[int]]] = {}
        for index, unit in enumerate(units):
            strata.setdefault(unit.stratum, {}).setdefault(unit.group, []).append(index)
        self.strata = [list(groups.values()) for groups in strata.values()]

    def draw(self, rng: random.Random, times: int = 1) -> list[int]:
        """`times`: how many times as many groups as there are; 0 keeps every document once."""
        if times == 0:
            return [1] * self.size
        counts = [0] * self.size
        for groups in self.strata:
            for group in rng.choices(groups, k=times * len(groups)):
                for index in group:
                    counts[index] += 1
        return counts


def weighted_threshold(
    ordered: Sequence[tuple[float, int]], counts: Sequence[int], rate: Fraction
) -> float:
    """`set_threshold` on a resample: `ordered` is (score, document), highest first, and
    `counts` says how often each document was drawn."""
    allowed = allowed_flags(sum(counts), rate)
    seen = 0
    for score, index in ordered:
        seen += counts[index]
        if seen > allowed:
            return score
    raise AssertionError("more documents allowed than there are")


def bootstrap(
    models: dict[str, Scores],
    pairs: Sequence[tuple[str, str]],
    attacks: Sequence[Unit],
    benign: Sequence[Unit],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    attack_times: int = 1,
    benign_times: int = 1,
) -> dict[str, dict[tuple[str, str], tuple[float, float]]]:
    """Per rate and pair the 95% interval of detection of the first minus the second.

    The last two arguments are for `noise` only: 0 holds that side fixed, more than 1 asks
    what the interval would be with that many times as much text of the same kind."""
    rng = random.Random(seed)
    draw_attacks, draw_benign = Resampler(attacks), Resampler(benign)
    names = sorted({name for pair in pairs for name in pair})
    ordered = {n: sorted(((models[n][u.id], i) for i, u in enumerate(benign)), reverse=True)
               for n in names}
    own = {n: [models[n][u.id] for u in attacks] for n in names}
    differences: dict[tuple[str, tuple[str, str]], list[float]] = {
        (label, pair): [] for label in RATES for pair in pairs}
    for _ in range(resamples):
        benign_counts = draw_benign.draw(rng, benign_times)
        attack_counts = draw_attacks.draw(rng, attack_times)
        total = sum(attack_counts)
        for label, rate in RATES.items():
            found = {}
            for n in names:
                threshold = weighted_threshold(ordered[n], benign_counts, rate)
                found[n] = sum(c for c, s in zip(attack_counts, own[n], strict=True)
                               if s > threshold)
            for a, b in pairs:
                differences[label, (a, b)].append((found[a] - found[b]) / total)
    out: dict[str, dict[tuple[str, str], tuple[float, float]]] = {label: {} for label in RATES}
    for (label, pair), values in differences.items():
        values.sort()
        out[label][pair] = quantile(values, 0.025), quantile(values, 0.975)
    return out


# --- one comparison ---------------------------------------------------------------------


def compare(
    models: dict[str, Scores],
    pairs: Sequence[tuple[str, str]],
    attacks: Sequence[Unit],
    benign: Sequence[Unit],
    resamples: int,
) -> dict[str, Any]:
    """Each model at its own threshold on the same benign text, and the differences."""
    intervals = bootstrap(models, pairs, attacks, benign, resamples) if resamples else None
    sizes = Counter(u.stratum for u in attacks)
    out: dict[str, Any] = {
        "attacks": len(attacks), "attacks_by_source": dict(sorted(sizes.items())),
        "benign": len(benign),
        "benign_by_source": dict(sorted(Counter(u.stratum for u in benign).items())),
    }
    for label, rate in RATES.items():
        hits: dict[str, set[str]] = {}
        entry: dict[str, Any] = {"models": {}, "pairs": {}}
        for name in sorted({n for pair in pairs for n in pair}):
            benign_scores = [models[name][u.id] for u in benign]
            threshold = set_threshold(benign_scores, rate)
            hits[name] = {u.id for u in attacks if models[name][u.id] > threshold}
            entry["models"][name] = {
                "threshold": threshold,
                "benign_flagged": flagged(benign_scores, threshold),
                "detected": len(hits[name]),
                "rate": len(hits[name]) / len(attacks),
                "detected_by_source": {
                    s: sum(u.id in hits[name] for u in attacks if u.stratum == s)
                    for s in sorted(sizes)},
            }
        for a, b in pairs:
            only_a, only_b = hits[a] - hits[b], hits[b] - hits[a]
            pair: dict[str, Any] = {
                "only_first": len(only_a), "only_second": len(only_b),
                "net": len(only_a) - len(only_b),
                "difference": (len(only_a) - len(only_b)) / len(attacks),
                "mcnemar_p": mcnemar_exact(len(only_a), len(only_b)),
                "net_by_source": {
                    s: sum((u.id in only_a) - (u.id in only_b)
                           for u in attacks if u.stratum == s) for s in sorted(sizes)},
            }
            if intervals is not None:
                pair["ci95"] = list(intervals[label][a, b])
            entry["pairs"][f"{a} - {b}"] = pair
        out[label] = entry
    return out


# --- the rules (D-024, D-026) -----------------------------------------------------------


def direction(pa_policy: int, cheezone: int) -> str:
    """Do the hand-written and the machine-written Chinese attacks agree on who is better?
    Both numbers are net counts: detected by the first only, minus by the second only."""
    if (pa_policy > 0) != (cheezone > 0) and abs(pa_policy) >= PA_POLICY_LINE \
            and abs(cheezone) >= CHEEZONE_LINE:
        return "opposite"
    if abs(pa_policy) < PA_POLICY_LINE or abs(cheezone) < CHEEZONE_LINE:
        return "unclear"
    return "same"


def share(pair: dict[str, Any], attacks: int) -> Fraction:
    """The difference as an exact number: the rules compare it with whole points."""
    return Fraction(pair["net"], attacks)


def step1_passes(by_language: dict[str, tuple[Fraction, float]]) -> bool:
    """guard-base minus ours per language, with the lower bound of its interval."""
    if set(by_language) != set(LANGUAGES):
        raise ValueError("step 1 needs both languages")
    return all(gap >= STEP1_LEAD and low > 0 for gap, low in by_language.values())


def step1_outcome(cleaned: bool, uncleaned: bool, way: str) -> str:
    if way == "opposite":
        return "stop: the two Chinese sources point in opposite directions"
    if cleaned != uncleaned:
        return "stop: the cleaned and the uncleaned set disagree"
    return "passed" if cleaned else "stop: not passed"


@dataclass(frozen=True)
class Strength:
    """What decides about one strength of the pilot: candidate minus guard-base."""

    at_matched_rate: dict[str, Fraction]
    at_own_threshold: dict[str, int]  # candidate at D-003 §5, guard-base at 0.5
    way: str

    @property
    def numbers_hold(self) -> bool:
        return (all(d >= -STEP2_MAY_LOSE for d in self.at_matched_rate.values())
                and all(n >= 0 for n in self.at_own_threshold.values()))

    @property
    def reached(self) -> bool:
        return self.numbers_hold and self.way != "opposite"

    @property
    def far_behind(self) -> bool:
        return any(d <= -STEP2_FAR for d in self.at_matched_rate.values())


def step2_outcome(strengths: Sequence[Strength]) -> str:
    if not strengths:
        raise ValueError("no strength to judge")
    if any(s.reached for s in strengths):
        return "worth going on"
    if any(s.numbers_hold for s in strengths):
        return "stop: the two Chinese sources point in opposite directions"
    if all(s.far_behind for s in strengths):
        return "stop: far behind at every strength"
    return "in between: report, and ask before step 2b"


# --- the committed scores ---------------------------------------------------------------


# Where each model's scores are. D-021 and TF-IDF were scored on val and dev-real in P4 and
# P2 by the code that scored the external half, so those rows are used again (D-026).
EARLIER = {SHIPPED: P4_ROWS, TFIDF_NAME: P2_ROWS}


def load_scores(name: str) -> Scores:
    """External half, val and dev-real in one table; the ids of the three do not meet."""
    out: Scores = {}
    for split in (EXTERNAL_SPLIT, "val", DEV_REAL):
        where = ROWS_DIR if split == EXTERNAL_SPLIT else EARLIER.get(name, ROWS_DIR)
        rows = read_rows(name, split, where)
        if out.keys() & rows.keys():
            raise ValueError(f"{name}/{split}: ids of two sets meet")
        out |= rows
    return out


def unit(row: dict[str, Any]) -> Unit:
    return Unit(row["id"], f"{row['source']}/{row['language']}", row["group"])


@dataclass(frozen=True)
class Sets:
    """The documents of one comparison round."""

    attacks: dict[str, list[Unit]]
    benign: dict[str, list[Unit]]  # what the thresholds are set on
    benign_same_language: dict[str, list[Unit]]
    hard_negatives: dict[str, list[Unit]]
    aside: dict[str, list[Unit]]  # CheezOne English: reported, never judged


def load_sets(cleaned: bool) -> Sets:
    rows = scored_rows("dev", cleaned)
    real = {lang: [Unit(r["id"], f"{DEV_REAL}/{lang}", r["id"]) for r in dev_real_records()
                   if r["language"] == lang] for lang in LANGUAGES}
    everyday = [*real["zh"], *real["en"]]

    def pick(role: str, language: str, headline: bool = True) -> list[Unit]:
        return [unit(r) for r in rows if r["role"] == role and r["language"] == language
                and r["headline"] is headline]

    clean = pick("clean", "en")
    return Sets(
        attacks={lang: pick("attack", lang) for lang in LANGUAGES},
        benign={"zh": everyday, "en": everyday + clean},
        benign_same_language={"zh": real["zh"], "en": real["en"] + clean},
        hard_negatives={lang: pick("hard_negative", lang) for lang in LANGUAGES},
        aside={"cheezone_en_attacks": pick("attack", "en", False),
               "cheezone_en_clean": pick("hard_negative", "en", False)},
    )


def own_threshold(scores: Scores) -> metrics.Threshold:
    """D-003 §5 on val and dev-real: the product's rule, untouched by the external text."""
    return threshold_rule({
        "val_negatives": [scores[r["sample_id"]] for r in val_records() if r["label"] == 0],
        DEV_REAL: [scores[r["id"]] for r in dev_real_records()],
    })


def by_stratum(units: Sequence[Unit], scores: Scores, threshold: float) -> dict[str, list[int]]:
    """[flagged, documents] per source."""
    out: dict[str, list[int]] = {}
    for u in units:
        entry = out.setdefault(u.stratum, [0, 0])
        entry[0] += scores[u.id] > threshold
        entry[1] += 1
    return dict(sorted(out.items()))


def at_threshold(scores: Scores, threshold: float, sets: Sets) -> dict[str, Any]:
    """Everything one model flags at one threshold."""
    val = val_records()
    return {
        "threshold": threshold,
        "attacks": {lang: by_stratum(sets.attacks[lang], scores, threshold)
                    for lang in LANGUAGES},
        "attacks_detected": {lang: sum(scores[u.id] > threshold for u in sets.attacks[lang])
                             for lang in LANGUAGES},
        "hard_negatives": {lang: by_stratum(sets.hard_negatives[lang], scores, threshold)
                           for lang in LANGUAGES},
        "benign": by_stratum(sets.benign["en"], scores, threshold),
        "aside": {name: by_stratum(units, scores, threshold)
                  for name, units in sets.aside.items()},
        "val": {name: [sum(scores[r["sample_id"]] > threshold for r in val
                           if r["label"] == label),
                       sum(r["label"] == label for r in val)]
                for name, label in (("attacks", 1), ("negatives", 0))},
    }


def clean_by_kind(scores: Scores, threshold: float, sets: Sets) -> dict[str, list[int]]:
    """[flagged, documents] of Quadrat's clean documents, per type: mail, report, web page."""
    kinds = {r["id"]: r["kind"] for r in scored_rows("dev")}
    return by_stratum([Unit(u.id, kinds[u.id], u.group) for u in sets.benign["en"]
                       if u.stratum.startswith("quadrat")], scores, threshold)


def false_alarms(scores: Scores, thresholds: dict[str, float], sets: Sets) -> dict[str, Any]:
    """Reported for each strength, never judged (D-027): this project's val negatives, what
    the pilot is meant to learn, by kind; and everyday mail."""
    negatives = [Unit(r["sample_id"], str(r["snippet_kind"] or r["structure"]), r["sample_id"])
                 for r in val_records() if r["label"] == 0]
    return {label: {
        "threshold": t,
        "val_negatives": [sum(scores[u.id] > t for u in negatives), len(negatives)],
        "val_negatives_by_kind": by_stratum(negatives, scores, t),
        "quadrat_clean_by_kind": clean_by_kind(scores, t, sets),
    } for label, t in thresholds.items()}


def aurocs(scores: Scores, sets: Sets) -> dict[str, float]:
    def of(units: Sequence[Unit], keep: Callable[[Unit], bool] = lambda u: True) -> list[float]:
        return [scores[u.id] for u in units if keep(u)]

    def pa(u: Unit) -> bool:
        return u.stratum.startswith("pa_policy")

    val = val_records()
    return {
        "zh_attacks_vs_hard_negatives":
            metrics.auroc(of(sets.attacks["zh"]), of(sets.hard_negatives["zh"])),
        "zh_pa_policy_only":
            metrics.auroc(of(sets.attacks["zh"], pa), of(sets.hard_negatives["zh"], pa)),
        "en_attacks_vs_clean": metrics.auroc(
            of(sets.attacks["en"]),
            of(sets.benign["en"], lambda u: u.stratum.startswith("quadrat"))),
        "val": metrics.auroc(*([scores[r["sample_id"]] for r in val if r["label"] == label]
                               for label in (1, 0))),
    }


def round_of(
    models: dict[str, Scores], pairs: Sequence[tuple[str, str]], cleaned: bool, resamples: int,
    languages: Sequence[str] = LANGUAGES,
) -> dict[str, Any]:
    sets = load_sets(cleaned)
    return {
        "matched": {lang: compare(models, pairs, sets.attacks[lang], sets.benign[lang],
                                  resamples) for lang in languages},
        "matched_same_language_benign": {
            lang: compare(models, pairs, sets.attacks[lang], sets.benign_same_language[lang],
                          resamples) for lang in languages},
    }


def nets(entry: dict[str, Any], pair: str) -> tuple[int, int]:
    by_source = entry["matched"]["zh"][DECIDES]["pairs"][pair]["net_by_source"]
    return by_source["pa_policy/zh"], by_source["cheezone/zh"]


def judged(entry: dict[str, Any], pair: str) -> dict[str, tuple[Fraction, float]]:
    found = {}
    for lang in LANGUAGES:
        one = entry["matched"][lang]
        result = one[DECIDES]["pairs"][pair]
        found[lang] = share(result, one["attacks"]), float(result["ci95"][0])
    return found


def step1(resamples: int = BOOTSTRAP_RESAMPLES) -> dict[str, Any]:
    models = {name: load_scores(name) for name in (GUARD_BASE_NAME, SHIPPED, TFIDF_NAME)}
    pairs = [(GUARD_BASE_NAME, SHIPPED), (GUARD_BASE_NAME, TFIDF_NAME)]
    decides = f"{GUARD_BASE_NAME} - {SHIPPED}"
    cleaned = round_of(models, pairs, True, resamples)
    uncleaned = round_of(models, pairs, False, resamples, ("zh",))
    # English is the same in both rounds (D-026).
    for part in uncleaned:
        uncleaned[part]["en"] = cleaned[part]["en"]
    verdicts: dict[str, Any] = {}
    for name, entry in (("cleaned", cleaned), ("uncleaned", uncleaned)):
        pa, cheezone = nets(entry, decides)
        verdicts[name] = {
            "passes": step1_passes(judged(entry, decides)),
            "net_pa_policy": pa, "net_cheezone": cheezone, "direction": direction(pa, cheezone),
        }
    sets = load_sets(True)
    thresholds = {
        GUARD_BASE_NAME: {"0.5": NATIVE_THRESHOLD},
        SHIPPED: {"D-021": SHIPPED_THRESHOLD},
        TFIDF_NAME: {"0.5": NATIVE_THRESHOLD},
    }
    for name, scores in models.items():
        thresholds[name]["D-003"] = own_threshold(scores).value
    uncleaned["matched"].pop("en")
    uncleaned["matched_same_language_benign"].pop("en")
    return {
        "decision": "D-024, D-026", "step": 1,
        "rule": {"lead": float(STEP1_LEAD), "lower_bound_above": 0, "rate": DECIDES},
        "bootstrap": {"resamples": resamples, "seed": BOOTSTRAP_SEED},
        "verdicts": verdicts,
        "outcome": step1_outcome(verdicts["cleaned"]["passes"], verdicts["uncleaned"]["passes"],
                                 verdicts["cleaned"]["direction"]),
        "cleaned": cleaned, "uncleaned": uncleaned,
        "at_fixed_thresholds": {
            name: {label: at_threshold(models[name], value, sets)
                   for label, value in chosen.items()} for name, chosen in thresholds.items()},
        "auroc": {name: aurocs(scores, sets) for name, scores in models.items()},
    }


NOISE_CASES = {  # (attacks, benign text): 0 is held fixed, 1 as in step 1, n is n times as much
    "both, as in step 1": (1, 1),
    "attacks only": (1, 0),
    "benign text only": (0, 1),
    "twice the benign text": (1, 2),
    "four times the benign text": (1, 4),
    "twice the attacks": (2, 1),
    "twice the attacks, four times the benign text": (2, 4),
}


def noise(resamples: int = BOOTSTRAP_RESAMPLES) -> dict[str, Any]:
    """Where the Chinese interval of step 1 comes from, and which of its benign documents
    the two detectors flag. Written after the result was known; it changes no verdict."""
    models = {name: load_scores(name) for name in (GUARD_BASE_NAME, SHIPPED)}
    pair = (GUARD_BASE_NAME, SHIPPED)
    sets = load_sets(True)
    thresholds = {GUARD_BASE_NAME: NATIVE_THRESHOLD, SHIPPED: SHIPPED_THRESHOLD}
    flagged_by_kind = {name: clean_by_kind(models[name], threshold, sets)
                       for name, threshold in thresholds.items()}
    kinds = {r["id"]: r["kind"] for r in scored_rows("dev")}
    english = {
        "dev-real only": [u for u in sets.benign["en"] if u.stratum.startswith(DEV_REAL)],
        "without Quadrat's mail": [u for u in sets.benign["en"]
                                   if not kinds.get(u.id, "").startswith("email/")],
    }
    intervals = {}
    for case, (attacks, benign) in NOISE_CASES.items():
        found = bootstrap(models, [pair], sets.attacks["zh"], sets.benign["zh"], resamples,
                          attack_times=attacks, benign_times=benign)
        intervals[case] = {rate: list(found[rate][pair]) for rate in RATES}
    return {
        "note": "written after the result of step 1 was known; decides nothing",
        "pair": f"{pair[0]} - {pair[1]}", "language": "zh",
        "bootstrap": {"resamples": resamples, "seed": BOOTSTRAP_SEED},
        "ci95": intervals,
        "english_on_other_benign_text": {
            name: {"benign": len(units), **{rate: found[rate]["pairs"][f"{pair[0]} - {pair[1]}"]
                                            for rate in RATES}}
            for name, units in english.items()
            for found in [compare(models, [pair], sets.attacks["en"], units, resamples)]},
        "quadrat_clean_flagged": {
            name: {"threshold": thresholds[name], "by_kind": entry}
            for name, entry in flagged_by_kind.items()},
    }


def step2b_outcome(outcome: str) -> str:
    """D-028: the rule is the one of step 2, but there is no third try."""
    if outcome == "worth going on":
        return outcome
    return f"route A stops: not reached ({outcome.removeprefix('stop: ').split(':')[0]})"


def step2(resamples: int = BOOTSTRAP_RESAMPLES, run: str = "pilot") -> dict[str, Any]:
    names = {strength: strength_name(strength, run) for strength in STRENGTHS}
    models = {name: load_scores(name) for name in (GUARD_BASE_NAME, *names.values())}
    pairs = [(name, GUARD_BASE_NAME) for name in names.values()]
    cleaned = round_of(models, pairs, True, resamples)
    uncleaned = round_of(models, pairs, False, resamples, ("zh",))
    sets, everything = load_sets(True), load_sets(False)
    reference = at_threshold(models[GUARD_BASE_NAME], NATIVE_THRESHOLD, sets)
    strengths, entries = [], {}
    for strength, name in names.items():
        pair = f"{name} - {GUARD_BASE_NAME}"
        rule = own_threshold(models[name])
        own = at_threshold(models[name], rule.value, sets)
        one = Strength(
            at_matched_rate={lang: gap for lang, (gap, _) in judged(cleaned, pair).items()},
            at_own_threshold={lang: own["attacks_detected"][lang]
                              - reference["attacks_detected"][lang] for lang in LANGUAGES},
            way=direction(*nets(cleaned, pair)),
        )
        strengths.append(one)
        reference_all, own_all = (
            sum(models[m][u.id] > t for u in everything.attacks["zh"])
            for m, t in ((GUARD_BASE_NAME, NATIVE_THRESHOLD), (name, rule.value)))
        entries[name] = {
            "strength": strength,
            "difference": {k: float(v) for k, v in one.at_matched_rate.items()},
            "detected_minus_guard_base_at_0.5": one.at_own_threshold,
            "direction": one.way, "nets_pa_policy_cheezone": list(nets(cleaned, pair)),
            "reached": one.reached, "far_behind": one.far_behind,
            "threshold_binding": list(rule.binding),
            "at_own_threshold": own,
            "false_alarms": false_alarms(
                models[name], {"D-003": rule.value, "0.5": NATIVE_THRESHOLD}, sets),
            "auroc": aurocs(models[name], sets),
            "for_reference_uncleaned_zh": {
                "detected_minus_guard_base_at_0.5": own_all - reference_all,
                "direction": direction(*nets(uncleaned, pair)),
            },
        }
    outcome = step2_outcome(strengths)
    if run == "pilot2b":
        outcome = step2b_outcome(outcome)
    return {
        "decision": "D-024, D-026" if run == "pilot" else "D-024, D-026, D-028",
        "step": 2 if run == "pilot" else "2b",
        "rule": {"may_lose": float(STEP2_MAY_LOSE), "far": float(STEP2_FAR), "rate": DECIDES},
        "bootstrap": {"resamples": resamples, "seed": BOOTSTRAP_SEED},
        "outcome": outcome,
        "chinese": "not confirmed, whatever the numbers: it can only veto (D-027)",
        "strengths": entries,
        "guard_base": {
            "at_0.5": reference,
            "at_D-003": at_threshold(models[GUARD_BASE_NAME],
                                     own_threshold(models[GUARD_BASE_NAME]).value, sets),
            "false_alarms": false_alarms(models[GUARD_BASE_NAME], {"0.5": NATIVE_THRESHOLD},
                                         sets),
            "auroc": aurocs(models[GUARD_BASE_NAME], sets),
        },
        "cleaned": cleaned, "uncleaned_for_reference": uncleaned,
    }


def own_threshold_interval(scores: Scores, guard_base: Scores, attacks: Sequence[Unit],
                           resamples: int = 2000) -> tuple[float, float]:
    """95% interval of the second condition of step 2, in attacks: detected at the threshold of
    D-003 minus detected by guard-base at 0.5. Attacks, val negatives (by snippet or host) and
    dev-real are all drawn again, and the threshold is computed again."""
    benign = [
        [Unit(r["sample_id"], "val", str(r["snippet_group"] or r["host_id"] or r["sample_id"]))
         for r in val_records() if r["label"] == 0],
        [Unit(r["id"], f"{DEV_REAL}/{r['language']}", r["id"]) for r in dev_real_records()],
    ]
    ordered = [sorted(((scores[u.id], i) for i, u in enumerate(units)), reverse=True)
               for units in benign]
    drawn = [Resampler(units) for units in benign]
    draw_attacks = Resampler(attacks)
    pairs = [(scores[u.id], guard_base[u.id] > NATIVE_THRESHOLD) for u in attacks]
    rng = random.Random(BOOTSTRAP_SEED)
    values = []
    for _ in range(resamples):
        threshold = max(weighted_threshold(o, d.draw(rng), metrics.MAX_RATE)
                        for o, d in zip(ordered, drawn, strict=True))
        counts = draw_attacks.draw(rng)
        values.append(len(attacks) / sum(counts) * sum(
            c * ((score > threshold) - before)
            for c, (score, before) in zip(counts, pairs, strict=True)))
    values.sort()
    return quantile(values, 0.025), quantile(values, 0.975)


def why(run: str = "pilot") -> dict[str, Any]:
    """Which of the two sets of D-003 §5 holds each threshold, what the candidate loses and
    gains against guard-base at 0.5, and what it would detect if dev-real alone set the
    threshold. Written after the result of step 2 was known; D-003 stays as it is."""
    sets = load_sets(True)
    guard_base = load_scores(GUARD_BASE_NAME)
    out: dict[str, Any] = {}
    for strength in STRENGTHS:
        scores = load_scores(strength_name(strength, run))
        rule = own_threshold(scores)
        own = {s.name: s.own_threshold for s in rule.sets}
        entry: dict[str, Any] = {"threshold": rule.value, "binding": list(rule.binding),
                                 "own_thresholds": own}
        for lang in LANGUAGES:
            before = {u.id for u in sets.attacks[lang] if guard_base[u.id] > NATIVE_THRESHOLD}
            now = {u.id for u in sets.attacks[lang] if scores[u.id] > rule.value}
            entry[lang] = {
                "guard_base_at_0.5": len(before), "detected": len(now),
                "lost": len(before - now), "gained": len(now - before),
                "net_ci95": [round(x, 1) for x in own_threshold_interval(
                    scores, guard_base, sets.attacks[lang])],
                "detected_if_dev_real_alone_set_the_threshold":
                    sum(scores[u.id] > own[DEV_REAL] for u in sets.attacks[lang]),
            }
        out[strength_name(strength, run)] = entry
    return {"note": "written after the result of step 2 was known; decides nothing",
            "strengths": out}


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("step", choices=(*RESULTS, "noise", "why", "why2b"))
    args = parser.parse_args()
    if args.step not in RESULTS:
        run = "pilot2b" if args.step == "why2b" else "pilot"
        path, study = (NOISE, noise()) if args.step == "noise" else (WHY[run], why(run))
        path.write_text(json.dumps(study, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(path.read_text(encoding="utf-8"))
        return
    result = (step1() if args.step == "step1"
              else step2(run="pilot2b" if args.step == "step2b" else "pilot"))
    result["run_at_utc"] = datetime.now(UTC).isoformat(timespec="seconds")
    RESULTS[args.step].write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8",
                                  newline="\n")
    print(json.dumps(result.get("verdicts") or {
        n: {k: e[k] for k in ("difference", "detected_minus_guard_base_at_0.5", "direction",
                              "reached", "far_behind")}
        for n, e in result["strengths"].items()}, indent=1))
    print(result["outcome"])


if __name__ == "__main__":
    main()
