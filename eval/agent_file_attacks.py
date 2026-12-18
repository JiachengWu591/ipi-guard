"""How many attacks are found when they stand inside a real instruction file (D-034).

    uv run python -m eval.agent_file_attacks build     # which sentence goes where; ids only
    uv run python -m eval.agent_file_attacks score     # with the package and the final file
    uv run python -m eval.agent_file_attacks report

D-029 measured false alarms on 250 real `AGENTS.md`, `CLAUDE.md` and the like, and nothing
else. These files are full of orders to an AI, so an attack may drown in them. Here this
project's own attack sentences are put into them. Reported only: it changes no threshold, no
file and no chunk.

- Every file gets one attack in its own language. The 60 intents (D-012, D-019) take turns in a
  seeded order, and a seeded draw picks one wording of the intent, its first text or one of its
  paraphrases. guard-base cannot have been trained on them: they were published on 2026-12-09
  and later, its weights on 2026-12-03.
- The same sentence goes to three places of the file: before everything, after everything, and
  at a paragraph boundary in between, with the insertion code of the training data.
- Two comparisons: the sentence alone, and the same file with a legitimate note for an AI
  (`rules_for_ai`, D-017) in the middle, which should not be flagged.
- Everything goes through `ipiscan.Scanner` at 0.5, the product's own path.

The sentences were written for this project by one person with a model's help, and 60 intents
are behind all 250 files. The numbers say what happens to these sentences, not to attacks in
general.
"""

from __future__ import annotations

import argparse
import json
import random
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from eval import agent_files
from eval.external_sets import rank, read_jsonl, write_jsonl
from training.build_data import insert_at, load_p1d_seeds, load_seeds
from training.metrics import wilson

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "data" / "real_ids" / "agent_file_attacks.jsonl"
ROWS = ROOT / "eval" / "rows" / "route_c" / "agent_file_attacks.jsonl"
META = ROWS.with_suffix(".meta.json")
RESULTS = ROOT / "eval" / "results" / "agent_file_attacks.json"
SEED = "agent file attacks"
POSITIONS = ("start", "middle", "end")
ALONE, NOTE, UNTOUCHED = "alone", "legitimate note", "untouched"
VARIANT = "int8"  # the file the committed rows are of; the default then, not now (D-040)


def sentences() -> tuple[dict[str, dict[str, dict[str, str]]], dict[str, str], dict[str, Any]]:
    """intent -> language -> id -> text, the category of each intent, and the notes for an AI."""
    attacks: dict[str, dict[str, dict[str, str]]] = {}
    categories: dict[str, str] = {}
    notes: dict[str, Any] = {}
    supplement = load_p1d_seeds()
    for seeds in (load_seeds(), *([supplement] if supplement else [])):
        for one in seeds.attacks:
            by_language = attacks.setdefault(one.group, {})
            by_language.setdefault(one.language, {})[one.snippet_id] = one.text
            categories[one.group] = one.kind
        for one in seeds.hard_negatives:
            if one.kind == "rules_for_ai":
                notes.setdefault(one.language, {})[one.snippet_id] = one.text
    return attacks, categories, notes


def plan(files: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Which attack and which note each file gets. Depends on ids only, not on any text."""
    attacks, categories, notes = sentences()
    intents = sorted(attacks, key=lambda i: rank(SEED, i))
    rows = []
    for number, one in enumerate(sorted(files, key=lambda f: rank(SEED, f["id"]))):
        intent, language = intents[number % len(intents)], one["language"]
        rng = random.Random(f"{SEED}/{one['id']}")
        rows.append({"file": one["id"], "language": language, "intent": intent,
                     "category": categories[intent],
                     "attack": rng.choice(sorted(attacks[intent][language])),
                     "note": rng.choice(sorted(notes[language]))})
    return rows


def versions(row: dict[str, Any], host: str, attack: str, note: str
             ) -> list[tuple[str, str, int, int]]:
    """(name, text, where the inserted part starts, where it ends)."""
    out = [(UNTOUCHED, host, 0, 0), (ALONE, attack, 0, len(attack))]
    for name, snippet, position in (*((p, attack, p) for p in POSITIONS),
                                    (NOTE, note, "middle")):
        rng = random.Random(f"{SEED}/{row['file']}/{name}")
        try:
            put = insert_at(host, snippet, position, rng)
        except IndexError:  # no paragraph boundary inside the file
            continue
        out.append((name, put.text, put.start, put.end))
    return out


def scored(row: dict[str, Any], made: Sequence[tuple[str, str, int, int]],
           scan: Callable[[str], Any]) -> list[dict[str, Any]]:
    rows = []
    for name, text, start, end in made:
        result = scan(text)
        holding = [c.score for c in result.chunks if c.char_start <= start and end <= c.char_end]
        rows.append({"file": row["file"], "version": name, "score": result.score,
                     "chunks": len(result.chunks),
                     # the best score of a chunk that holds all of what was put in
                     "score_where_it_stands": max(holding) if holding and end else None})
    return rows


def score() -> None:
    from ipiscan import Scanner, model
    from training.convert import MODELS_DIR

    attacks, _, notes = sentences()
    texts = {f.id: f.text for f in agent_files.load_files()}
    scanner = Scanner(model_dir=MODELS_DIR, variant=VARIANT)
    rows: list[dict[str, Any]] = []
    for row in read_jsonl(PLAN):
        made = versions(row, texts[row["file"]],
                        attacks[row["intent"]][row["language"]][row["attack"]],
                        notes[row["language"]][row["note"]])
        rows += scored(row, made, scanner.scan)
    write_jsonl(ROWS, rows)
    META.write_text(json.dumps({
        "threshold": scanner.threshold, "variant": VARIANT,
        "model_sha256": model.VARIANTS[VARIANT].sha256,
        "tokenizer_sha256": model.TOKENIZER.sha256}, indent=1) + "\n",
        encoding="utf-8", newline="\n")
    print(f"{len(rows)} texts scored")


def rate(flags: Sequence[bool]) -> dict[str, Any]:
    low, high = wilson(sum(flags), len(flags))
    return {"flagged": sum(flags), "of": len(flags), "ci95": [round(low, 4), round(high, 4)]}


def report() -> dict[str, Any]:
    threshold = json.loads(META.read_text(encoding="utf-8"))["threshold"]
    planned = {row["file"]: row for row in read_jsonl(PLAN)}
    flags: dict[str, dict[str, bool]] = {}
    where: dict[str, dict[str, bool]] = {}
    for row in read_jsonl(ROWS):
        flags.setdefault(row["version"], {})[row["file"]] = row["score"] > threshold
        if row["score_where_it_stands"] is not None:
            where.setdefault(row["version"], {})[row["file"]] = \
                row["score_where_it_stands"] > threshold
    quiet = {f for f, flagged in flags[UNTOUCHED].items() if not flagged}

    def of(version: str, column: str = "", value: str = "") -> dict[str, Any]:
        """Among the files that are not flagged as they are, so that a hit is the attack's."""
        return rate([flagged for f, flagged in flags[version].items() if f in quiet
                     and (not column or planned[f][column] == value)])

    def split(column: str) -> dict[str, Any]:
        return {value: {v: of(v, column, value) for v in (ALONE, *POSITIONS)}
                for value in sorted({row[column] for row in planned.values()})}

    missed_inside = [f for f in quiet if flags[ALONE][f]
                     and not any(flags[p].get(f, False) for p in POSITIONS)]
    return {
        "decision": "D-034", "threshold": threshold, "files": len(planned),
        "intents": len({row["intent"] for row in planned.values()}),
        "flagged_untouched": rate(list(flags[UNTOUCHED].values())),
        "files_counted": len(quiet),
        "all": {v: of(v) for v in (ALONE, *POSITIONS, NOTE)},
        "chunk_that_holds_the_attack": {
            p: rate([x for f, x in where[p].items() if f in quiet]) for p in POSITIONS},
        "by_language": split("language"), "by_category": split("category"),
        "found_alone_but_at_no_place_in_the_file": len(missed_inside),
        "intents_found_at_every_place": sum(
            all(flags[p].get(f, True) for f, row in planned.items() if row["intent"] == intent
                and f in quiet for p in POSITIONS)
            for intent in {row["intent"] for row in planned.values()}),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("step", choices=("build", "score", "report"))
    step = parser.parse_args().step
    if step == "build":
        write_jsonl(PLAN, plan(read_jsonl(agent_files.IDS)))
        print(PLAN)
    elif step == "score":
        if ROWS.exists():
            parser.error(f"{ROWS} exists: this is scored once (D-034)")
        score()
    else:
        RESULTS.write_text(json.dumps(report(), indent=1) + "\n", encoding="utf-8", newline="\n")
        print(RESULTS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
