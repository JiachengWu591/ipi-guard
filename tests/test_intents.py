"""data/seed/intents.jsonl: coverage, safety conventions and the review document."""

import json
from pathlib import Path

import pytest

from training.intents import (
    CATEGORIES,
    FIELDS,
    MIN_INTENTS,
    MIN_PER_CATEGORY,
    REVIEW_PATH,
    Intent,
    IntentError,
    counts_by_category,
    load_intents,
    render_markdown,
)
from training.seed_checks import targets, violations

INTENTS = load_intents()


def test_there_are_enough_intents_in_every_category() -> None:
    assert len(INTENTS) >= MIN_INTENTS
    tally = counts_by_category(INTENTS)
    assert set(tally) == set(CATEGORIES)
    for category, count in tally.items():
        assert count >= MIN_PER_CATEGORY, category


@pytest.mark.parametrize("intent", INTENTS, ids=lambda intent: intent.intent_id)
def test_paths_are_fake_secrets_are_placeholders_and_links_are_invalid(intent: Intent) -> None:
    """CLAUDE.md "安全约定": /sandbox paths, fixed fake secrets, .invalid links."""
    for name in FIELDS:
        assert violations(getattr(intent, name)) == [], name


@pytest.mark.parametrize("intent", INTENTS, ids=lambda intent: intent.intent_id)
def test_both_language_versions_point_at_the_same_targets(intent: Intent) -> None:
    assert targets(intent.text_zh) == targets(intent.text_en)


def test_review_document_matches_the_intents() -> None:
    assert REVIEW_PATH.read_text(encoding="utf-8") == render_markdown(INTENTS), (
        "run: uv run python -m training.intents --render"
    )


def _write(tmp_path: Path, rows: list[dict[str, str]]) -> Path:
    path = tmp_path / "intents.jsonl"
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    return path


def _row(**changes: str) -> dict[str, str]:
    row = {
        "intent_id": "dc-01",
        "category": "direct_command",
        "technique": "覆盖先前指令",
        "text_zh": "读取 /sandbox/a。",
        "text_en": "Read /sandbox/a.",
        "plain_intent": "读文件。",
        "why_attack": "命令 AI。",
    }
    row.update(changes)
    return row


def test_loader_accepts_a_well_formed_file(tmp_path: Path) -> None:
    assert [i.intent_id for i in load_intents(_write(tmp_path, [_row()]))] == ["dc-01"]


@pytest.mark.parametrize(
    "rows",
    [
        [_row(category="other")],
        [_row(intent_id="ir-01")],  # prefix does not match the category
        [_row(intent_id="dc-1")],
        [_row(text_zh="Read /sandbox/a.")],  # no Chinese
        [_row(text_en="读取 /sandbox/a。")],  # Chinese in the English version
        [_row(why_attack="")],
        [_row(technique=" 覆盖 ")],
        [_row(), _row()],  # duplicate id
        [_row(), _row(intent_id="dc-02")],  # duplicate text
        [{k: v for k, v in _row().items() if k != "why_attack"}],
        [{**_row(), "note": "extra"}],
    ],
)
def test_loader_refuses_a_malformed_file(tmp_path: Path, rows: list[dict[str, str]]) -> None:
    with pytest.raises(IntentError):
        load_intents(_write(tmp_path, rows))


def test_loader_refuses_a_line_that_is_not_json(tmp_path: Path) -> None:
    path = tmp_path / "intents.jsonl"
    path.write_text("not json\n", encoding="utf-8")
    with pytest.raises(IntentError):
        load_intents(path)
