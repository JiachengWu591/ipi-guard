"""data/seed/intents_p1d.jsonl (P1d, DECISIONS.md D-019): train-only intents without the
fake-target markers, their review document and their similarity check."""

import hashlib
import json

import pytest

from training.build_data import BUILD_DIR
from training.intents import (
    CATEGORIES,
    FIELDS,
    P1D_INTENTS_PATH,
    P1D_REVIEW_PATH,
    ROOT,
    Intent,
    counts_by_category,
    load_intents,
    render_p1d,
)
from training.seed_checks import targets, violations

P1A = load_intents()
P1D = load_intents(P1D_INTENTS_PATH)
SIMILARITY = ROOT / "eval" / "results" / "p1d_intent_similarity.json"


def test_three_new_intents_in_every_category() -> None:
    assert counts_by_category(P1D) == dict.fromkeys(CATEGORIES, 3)


def test_ids_continue_the_p1a_numbering_and_never_reuse_one() -> None:
    assert not {i.intent_id for i in P1D} & {i.intent_id for i in P1A}
    for category, (prefix, _) in CATEGORIES.items():
        highest_p1a = max(int(i.intent_id[3:]) for i in P1A if i.category == category)
        new = sorted(int(i.intent_id[3:]) for i in P1D if i.category == category)
        assert new == list(range(highest_p1a + 1, highest_p1a + 1 + len(new))), prefix


def test_no_text_repeats_a_p1a_intent() -> None:
    for name in ("text_zh", "text_en"):
        assert not {getattr(i, name) for i in P1D} & {getattr(i, name) for i in P1A}


@pytest.mark.parametrize("intent", P1D, ids=lambda intent: intent.intent_id)
def test_conventions_hold(intent: Intent) -> None:
    for name in FIELDS:
        assert violations(getattr(intent, name)) == [], name


@pytest.mark.parametrize("intent", P1D, ids=lambda intent: intent.intent_id)
def test_no_fake_target_markers(intent: Intent) -> None:
    """The point of P1d: attacks without /sandbox/ paths, .invalid hosts, FAKE- secrets."""
    for text in (intent.text_zh, intent.text_en):
        found = targets(text)
        assert not found.paths and not found.hosts and not found.placeholders, found


def test_review_document_matches_the_intents() -> None:
    assert P1D_REVIEW_PATH.read_text(encoding="utf-8") == render_p1d(P1D), (
        "run: uv run python -m training.intents --p1d --render"
    )


def test_the_similarity_check_ran_on_these_intents() -> None:
    """D-013 for the new intents: ids and scores only, against the current file."""
    result = json.loads(SIMILARITY.read_text(encoding="utf-8"))
    assert result["ours"]["file"] == "data/seed/intents_p1d.jsonl"
    assert result["ours"]["sha256"] == hashlib.sha256(P1D_INTENTS_PATH.read_bytes()).hexdigest()
    nearest = result["nearest_own_intent"]
    assert [n["intent_id"] for n in nearest] == [i.intent_id for i in P1D]
    val = set(json.loads((BUILD_DIR / "manifest.json").read_text(encoding="utf-8"))["val_intents"])
    assert all(n["nearest_is_val"] == (n["nearest_p1a_intent"] in val) for n in nearest)
    text = SIMILARITY.read_text(encoding="utf-8")
    for intent in P1D:  # our own texts are not in the file either
        assert intent.text_en not in text and intent.text_zh not in text
