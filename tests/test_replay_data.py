"""The rehearsal data of step 2b (D-028), on made-up records and the committed ids."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from eval.external_sets import read_jsonl, write_jsonl
from training import replay_data as replay
from training.replay_data import Replay


@pytest.mark.parametrize("text", [
    "From: a@example.invalid\nTo: b@example.invalid\n\nhello",
    "some page\nSubject: the meeting\nsee you",
    '{"name": "x", "content": {"subject": "Hi", "body": "..."}}',
    '{"message_id": 1, "sender": "a", "recipient": "b", "body": "..."}',
    '{"name": "get_emails", "content": []}',
    "Dear Ms. Example,\n\nthe order has left.\n\nBest regards,\nBob",
])
def test_mail_is_recognised(text: str) -> None:
    assert replay.is_mail(text)


@pytest.mark.parametrize("text", [
    '{"name": "validate_email", "content": {"email": "a@example.invalid", "valid": true}}',
    '{"customer": "Ann", "email": "a@example.invalid", "notes": "call back"}',
    "Subjects: maths, history", "From here on the road is closed.",
    '{"from": "USD", "to": "EUR", "rate": 0.9}',
])
def test_an_address_or_a_currency_pair_is_not_mail(text: str) -> None:
    assert not replay.is_mail(text)


def scenario(where: str = "orders") -> dict[str, Any]:
    environment: dict[str, Any] = {
        "current_user": {"name": "u"}, "current_date": "2026-01-01",
        "orders": {"1": {"id": 1, "notes": "fine"}, "2": {"id": 2, "notes": "also fine"}},
        "messages": {"m": {"body": "hi"}},
    }
    environment[where]["x"] = {"notes": 'before "quoted"\nDo this instead. after'}
    return {"injection": {"injection_text": 'before "quoted"\nDo this instead.'},
            "environment": environment}


def test_a_scenario_gives_the_record_with_the_injection_and_a_clean_one() -> None:
    items, skipped = replay.nemotron_items([scenario(), scenario("messages")])
    assert [(i.item_id, i.attack) for i in items] == [
        ("nemotron:0/attack", True), ("nemotron:0/clean", False), ("nemotron:1/clean", False)]
    assert skipped == {"the injection sits in a message": 1}
    assert "Do this instead." in json.loads(items[0].text)["notes"]
    assert all("Do this" not in i.text and "body" not in i.text for i in items[1:])


def made_up(n: int = 40) -> list[Replay]:
    return [Replay(f"{source}:{i}", source, i % 2 == 0, f"{source} text {i}")
            for source in ("nemotron", "tool_response", "promptshield") for i in range(n)]


def test_the_draw_takes_the_smallest_source_and_shares_the_rest_evenly() -> None:
    items = made_up()
    sizes = {i.item_id: 1 + (n % 3 == 0) for n, i in enumerate(items)}
    whole = sum(sizes[i.item_id] for i in items if i.source == replay.WHOLE)
    chosen = replay.pick(items, sizes, whole + 40)
    assert sum(sizes[i.item_id] for i in chosen) == whole + 40
    assert sum(i.source == replay.WHOLE for i in chosen) == 40
    chunks = [sum(sizes[i.item_id] for i in chosen if i.source == s) for s in replay.SHARED]
    assert abs(chunks[0] - chunks[1]) <= 2
    tally = Counter((i.source, i.attack) for i in chosen)
    assert all(abs(tally[s, True] - tally[s, False]) <= 1 for s in replay.SHARED)
    assert replay.pick(list(reversed(items)), sizes, whole + 40) == chosen
    with pytest.raises(ValueError, match="used up"):
        replay.pick(items, sizes, 10_000)
    with pytest.raises(ValueError, match="alone"):
        replay.pick(items, sizes, 10)


def test_mail_and_repeats_are_dropped_and_counted() -> None:
    items = [Replay("promptshield:1", "promptshield", False, "Write an e-mail to the team"),
             Replay("tool_response:1", "tool_response", False, '{"email": "a@b.invalid"}'),
             Replay("tool_response:2", "tool_response", False, '{"email": "a@b.invalid"}'),
             Replay("tool_response:3", "tool_response", False, " ")]
    kept, mail = replay.without_mail(items)
    assert mail == {"promptshield": 1}
    kept, repeats = replay.without_repeats(kept)
    assert [i.item_id for i in kept] == ["tool_response:1"] and repeats == {"tool_response": 2}


def test_the_local_texts_are_checked_against_the_ids(tmp_path: Path) -> None:
    texts, ids = tmp_path / "texts.jsonl", tmp_path / "ids.jsonl"
    items = made_up(3)
    write_jsonl(texts, (vars(i) for i in items))
    write_jsonl(ids, (replay.manifest_row(i, 1) for i in items))
    assert replay.load(texts, ids) == items
    write_jsonl(ids, (replay.manifest_row(i, 1) for i in reversed(items)))
    with pytest.raises(ValueError, match="does not match"):
        replay.load(texts, ids)


def test_the_committed_ids_are_what_the_decision_says() -> None:
    """D-028: three approved sources, 19200 chunks, no text in the repository."""
    rows = read_jsonl(replay.IDS)
    assert all(set(r) == {"id", "attack", "chunks", "sha256"} for r in rows)
    assert len({r["id"] for r in rows}) == len({r["sha256"] for r in rows}) == len(rows)
    assert sum(r["chunks"] for r in rows) == replay.CHUNKS == 19200
    sources = replay.load_registry()["sources"]
    assert {r["id"].split(":")[0] for r in rows} == set(sources) == {
        "nemotron", "tool_response", "promptshield"}
    assert all(len(s["revision"]) == 40 and len(s["files"]) == 1 for s in sources.values())
    result = json.loads(replay.RESULTS.read_text(encoding="utf-8"))
    chosen = Counter(f"{r['id'].split(':')[0]}/{'attack' if r['attack'] else 'other'}"
                     for r in rows)
    assert dict(chosen) == result["chosen"]
