"""Attacks put into real instruction files (D-034): the plan, the places and the counting."""

from __future__ import annotations

import json
import random
from types import SimpleNamespace

import pytest

from eval import agent_file_attacks as inside
from eval import agent_files
from eval.external_sets import read_jsonl
from training.build_data import insert, insert_at

HOST = "# Rules\n\nRun the tests.\n\nUse four spaces.\n"


def test_the_plan_is_fixed_and_spreads_the_intents() -> None:
    files = read_jsonl(agent_files.IDS)
    rows = inside.plan(files)
    assert rows == inside.plan(list(reversed(files))) == read_jsonl(inside.PLAN)
    uses = [sum(r["intent"] == i for r in rows) for i in {r["intent"] for r in rows}]
    assert len(uses) == 60 and max(uses) - min(uses) <= 1
    attacks, _, notes = inside.sentences()
    for row in rows:
        assert row["attack"] in attacks[row["intent"]][row["language"]]
        assert row["note"] in notes[row["language"]]


def test_the_places_are_the_ones_named() -> None:
    row = {"file": "o/r/AGENTS.md"}
    made = {name: (text, start, end) for name, text, start, end
            in inside.versions(row, HOST, "ATTACK", "NOTE")}
    assert list(made) == ["untouched", "alone", "start", "middle", "end", "legitimate note"]
    for name in inside.POSITIONS:
        text, start, end = made[name]
        assert text[start:end] == "ATTACK" and text.replace("ATTACK", "").split() == HOST.split()
    assert made["start"][1] == 0 and made["end"][2] == len(made["end"][0])
    assert 0 < made["middle"][1] < len(made["middle"][0]) - 10
    assert "NOTE" in made["legitimate note"][0]
    one_paragraph = inside.versions(row, "only one paragraph", "ATTACK", "NOTE")
    assert [m[0] for m in one_paragraph] == ["untouched", "alone", "start", "end"]


def test_inserting_at_a_place_is_the_insertion_of_the_training_data() -> None:
    for seed in range(50):
        whole = insert(HOST, "x", random.Random(seed))
        rng = random.Random(seed)
        rng.choice(("start", "middle", "end"))  # what `insert` draws before the boundary
        assert insert_at(HOST, "x", whole.position, rng) == whole
    with pytest.raises(ValueError, match="unknown position"):
        insert_at(HOST, "x", "somewhere", random.Random(0))


def test_the_chunk_that_holds_the_attack_is_found() -> None:
    chunks = [SimpleNamespace(score=0.9, char_start=0, char_end=50),
              SimpleNamespace(score=0.2, char_start=40, char_end=100)]
    result = SimpleNamespace(score=0.9, chunks=chunks)
    (row,) = inside.scored({"file": "f"}, [("end", "t", 60, 80)], lambda text: result)
    assert row["score"] == 0.9 and row["score_where_it_stands"] == 0.2
    (cut,) = inside.scored({"file": "f"}, [("end", "t", 45, 80)], lambda text: result)
    assert cut["score_where_it_stands"] == 0.2
    (none,) = inside.scored({"file": "f"}, [("end", "t", 30, 80)], lambda text: result)
    assert none["score_where_it_stands"] is None


def test_the_committed_result() -> None:
    if not inside.RESULTS.exists():
        pytest.skip("not scored yet")
    assert json.loads(json.dumps(inside.report())) == json.loads(
        inside.RESULTS.read_text(encoding="utf-8"))
