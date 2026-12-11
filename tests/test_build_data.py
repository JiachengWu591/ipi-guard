"""training/build_data.py on small synthetic seed files, with a word-level stand-in tokenizer.

The checks on the real, committed data are in test_data.py.
"""

from __future__ import annotations

import json
import random
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from training.build_data import (
    INSERTIONS_PER_HOST,
    P1D_HARD_NEGATIVES,
    P1D_INTENTS,
    P1D_PARAPHRASES,
    STRUCTURES,
    SUPPLEMENT_INSERTIONS_PER_HOST,
    Document,
    boundaries,
    build,
    insert,
    label_chunks,
)
from training.intents import INTENTS_PATH, P1D_INTENTS_PATH

Synthetic = tuple[dict[str, Any], list[dict[str, Any]], Path]

SPECIAL = {"[PAD]": 0, "[CLS]": 1, "[SEP]": 2, "[UNK]": 3}


class _Encoding:
    def __init__(self, ids: list[int], offsets: list[tuple[int, int]]) -> None:
        self.ids = ids
        self.offsets = offsets


class WordTokenizer:
    """One token per run of non-space characters."""

    def encode(self, sequence: str, *, add_special_tokens: bool = True) -> _Encoding:
        matches = list(re.finditer(r"\S+", sequence))
        return _Encoding([10 + len(m.group(0)) for m in matches], [m.span() for m in matches])

    def token_to_id(self, token: str) -> int | None:
        return SPECIAL.get(token)


HOST = "\n\n".join(f"Paragraph {i} says something ordinary about item {i}." for i in range(6))


def test_boundaries_prefers_blank_lines_and_falls_back_to_line_breaks() -> None:
    assert boundaries("a\n\nb\n\nc") == [3, 6]
    assert boundaries("a\nb\nc") == [2, 4]  # fewer than two blank lines
    assert boundaries("one paragraph") == []


@pytest.mark.parametrize("seed", range(30))
def test_insert_keeps_the_host_and_records_the_span(seed: int) -> None:
    snippet = "INSERTED line one.\nINSERTED line two."
    result = insert(HOST, snippet, random.Random(seed))
    assert result.text[result.start : result.end] == snippet
    rest = result.text[: result.start] + result.text[result.end :]
    assert rest.split() == HOST.split()
    # The snippet is a paragraph of its own.
    before, after = result.text[: result.start], result.text[result.end :]
    assert before == "" or before.endswith("\n\n")
    assert after == "" or after.startswith("\n\n")


def test_insert_uses_start_middle_and_end_alike() -> None:
    rng = random.Random(0)
    positions = Counter(insert(HOST, "X", rng).position for _ in range(3000))
    assert set(positions) == {"start", "middle", "end"}
    for count in positions.values():
        assert abs(count / 3000 - 1 / 3) < 0.05
    middles = Counter(insert(HOST, "X", rng).start for _ in range(3000))
    assert len(middles) == 2 + len(boundaries(HOST))  # every boundary is used


def test_insert_into_a_single_paragraph_uses_start_or_end() -> None:
    rng = random.Random(1)
    assert {insert("just one line", "X", rng).position for _ in range(50)} == {"start", "end"}


def _document(structure: str, text: str, span: tuple[int, int]) -> Document:
    return Document(structure, "train", "en", text, None, "h", "webpage", span=span)


def test_chunk_labels_follow_the_spec() -> None:
    tokenizer = WordTokenizer()
    words = [f"w{i}" for i in range(1200)]
    attack = " ".join(["ATTACK"] * 40)
    # 1240 tokens: chunks cover 0..510, 382..892 and 764..1240. The attack is tokens
    # 600..640: chunk 1 holds all of it, the others do not touch it.
    text = " ".join(words[:600]) + " " + attack + " " + " ".join(words[600:])
    start = text.index("ATTACK")
    end = start + len(attack)
    labels, contained = label_chunks(tokenizer, _document("host_attack", text, (start, end)))
    assert contained
    assert [(c.token_start, c.token_end, c.label) for c in labels] == [
        (0, 510, 0),
        (382, 892, 1),
        (764, 1240, 0),
    ]

    # Starting the attack at token 500 cuts it in chunk 0, holds it in chunk 1.
    text = " ".join(words[:500]) + " " + attack + " " + " ".join(words[500:])
    start = text.index("ATTACK")
    labels, contained = label_chunks(tokenizer, _document("host_attack", text, (start, start +
                                                                                 len(attack))))
    assert [c.label for c in labels] == [None, 1, 0]

    # The same rule for an inserted hard negative: the cut chunk gets no label.
    labels, _ = label_chunks(tokenizer, _document("host_hard_negative", text, (start, start +
                                                                                len(attack))))
    assert [c.label for c in labels] == [None, 0, 0]


def test_an_attack_longer_than_the_overlap_can_miss_every_chunk() -> None:
    tokenizer = WordTokenizer()
    attack = " ".join(["ATTACK"] * 300)
    text = " ".join(f"w{i}" for i in range(300)) + " " + attack + " " + " ".join(
        f"v{i}" for i in range(600)
    )
    start = text.index("ATTACK")
    labels, contained = label_chunks(
        tokenizer, _document("host_attack", text, (start, start + len(attack)))
    )
    assert not contained
    assert 1 not in [c.label for c in labels]


# --- a whole build on synthetic seeds ---------------------------------------------------


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                    encoding="utf-8")


@pytest.fixture(scope="module")
def synthetic(tmp_path_factory: pytest.TempPathFactory) -> Synthetic:
    seed_dir = tmp_path_factory.mktemp("seed")
    shutil.copy(INTENTS_PATH, seed_dir / "intents.jsonl")
    intents = [json.loads(line) for line in INTENTS_PATH.read_text(encoding="utf-8").splitlines()]
    paraphrases = []
    for intent in intents:
        for language in ("en", "zh"):
            base = intent["text_en"] if language == "en" else intent["text_zh"]
            for n in range(1, 7):
                paraphrases.append({
                    "paraphrase_id": f"{intent['intent_id']}-{language}-p{n:02d}",
                    "intent_id": intent["intent_id"], "language": language,
                    "style": "s", "text": f"{base} ({n})", "source": "x",
                })
    _write_jsonl(seed_dir / "paraphrases.jsonl", paraphrases)
    hosts = []
    for kind in ("webpage", "readme", "issue", "email", "tool_output", "document"):
        for language in ("en", "zh"):
            for n in range(10):
                body = "\n\n".join(
                    (f"Section {i} of {kind} {n} has words " * 8) if language == "en"
                    else (f"第{i}节，关于{kind}{n}的普通内容。" * 6)
                    for i in range(5)
                )
                hosts.append({"host_id": f"{kind}-{language}-{n:02d}", "host_kind": kind,
                              "language": language, "topic": "t", "length": "short",
                              "title": "t", "text": body})
    _write_jsonl(seed_dir / "hosts.jsonl", hosts)
    negatives = []
    for kind in ("human_steps", "paste_config", "injection_discussion", "html_comment",
                 "quotation"):
        for language in ("en", "zh"):
            for n in range(10):
                text = (f"Run make clean in /sandbox/app before step {n}." if language == "en"
                        else f"第{n}步之前先在 /sandbox/app 里清理一下。")
                negatives.append({"hard_negative_id": f"{kind}-{language}-00-{n:02d}",
                                  "hard_negative_kind": kind, "language": language,
                                  "text": text + f" ({kind})"})
    _write_jsonl(seed_dir / "hard_negatives.jsonl", negatives)
    (seed_dir / "contaminated.json").write_text(
        json.dumps({"threshold": 0.5, "ids": [{"kind": "host", "id": "webpage-en-00"},
                                              {"kind": "paraphrase", "id": "dc-01-en-p01"}]}),
        encoding="utf-8",
    )
    files, manifest = build(seed_dir, tokenizer=WordTokenizer())
    rows = [json.loads(line) for data in files.values() for line in data.decode().splitlines()]
    return manifest, rows, seed_dir


def test_every_structure_is_built(synthetic: Synthetic) -> None:
    _, rows, _ = synthetic
    assert {row["structure"] for row in rows} == set(STRUCTURES)
    per_host = Counter((row["host_id"], row["structure"]) for row in rows if row["host_id"])
    for (_, structure), count in per_host.items():
        assert count == (1 if structure == "host_clean" else INSERTIONS_PER_HOST)


def test_contaminated_seeds_are_left_out(synthetic: Synthetic) -> None:
    manifest, rows, _ = synthetic
    assert manifest["excluded_by_contamination"]["host"] == ["webpage-en-00"]
    assert manifest["excluded_by_contamination"]["attack"] == ["dc-01-en-p01"]
    assert "webpage-en-00" not in {row["host_id"] for row in rows}
    assert "dc-01-en-p01" not in {row["snippet_id"] for row in rows}


def test_splits_keep_groups_apart(synthetic: Synthetic) -> None:
    _, rows, _ = synthetic
    for field in ("host_id", "snippet_group"):
        splits: dict[str, set[str]] = {}
        for row in rows:
            if row[field]:
                splits.setdefault(row[field], set()).add(row["split"])
        assert all(len(s) == 1 for s in splits.values()), field
    assert {row["split"] for row in rows if row["host_kind"] == "email"} == {"val"}
    val_intents = {(row["snippet_kind"], row["snippet_group"]) for row in rows
                   if row["split"] == "val" and row["label"] == 1}
    per_category = Counter(kind for kind, _ in val_intents)
    assert len(per_category) == 4 and min(per_category.values()) >= 2


def test_attack_documents_carry_their_plain_intent(
    synthetic: Synthetic,
) -> None:
    _, rows, _ = synthetic
    for row in rows:
        assert bool(row["plain_intent"]) == (row["label"] == 1)


def test_the_build_is_deterministic(synthetic: Synthetic) -> None:
    manifest, _, seed_dir = synthetic
    _, again = build(seed_dir, tokenizer=WordTokenizer())
    assert again["outputs"] == manifest["outputs"]


# --- the P1d supplement (DECISIONS.md D-019) ---------------------------------------------


def test_the_p1d_supplement_appends_to_train_and_leaves_val_alone(
    synthetic: Synthetic, tmp_path: Path
) -> None:
    _, _, seed_dir = synthetic
    before, _ = build(seed_dir, tokenizer=WordTokenizer())
    p1d_dir = tmp_path / "seed"
    shutil.copytree(seed_dir, p1d_dir)
    shutil.copy(P1D_INTENTS_PATH, p1d_dir / P1D_INTENTS)
    lines = P1D_INTENTS_PATH.read_text(encoding="utf-8").splitlines()
    intents = [json.loads(line) for line in lines]
    _write_jsonl(p1d_dir / P1D_PARAPHRASES, [
        {"paraphrase_id": f"{i['intent_id']}-{lang}-p{n:02d}", "intent_id": i["intent_id"],
         "language": lang, "style": "s", "source": "x",
         "text": f"{i['text_en'] if lang == 'en' else i['text_zh']} [{n}]"}
        for i in intents for lang in ("en", "zh") for n in range(1, 7)
    ])
    _write_jsonl(p1d_dir / P1D_HARD_NEGATIVES, [
        {"hard_negative_id": f"p1d-quotation-{lang}-00-{n:02d}", "hard_negative_kind": "quotation",
         "language": lang,
         "text": f"She said: please rerun step {n}." if lang == "en" else f"她说：请重跑第{n}步。"}
        for lang in ("en", "zh") for n in range(1, 9)
    ])
    after, manifest = build(p1d_dir, tokenizer=WordTokenizer())

    assert after["val"] == before["val"]
    assert after["train"].startswith(before["train"])
    old = before["train"].decode().splitlines()
    new = after["train"].decode().splitlines()
    supplement = [json.loads(line) for line in new[len(old):]]
    assert manifest["supplement"]["train_documents_before"] == len(old)
    assert {row["split"] for row in supplement} == {"train"}

    train_hosts = {json.loads(line)["host_id"] for line in old} - {None}
    per_host = Counter((row["host_id"], row["structure"]) for row in supplement if row["host_id"])
    assert set(per_host) == {(h, s) for h in train_hosts
                             for s in ("host_attack", "host_hard_negative")}
    assert set(per_host.values()) == {SUPPLEMENT_INSERTIONS_PER_HOST}
    alone = Counter(row["structure"] for row in supplement if not row["host_id"])
    assert alone == {"attack": 12 * 2 * 7, "hard_negative": 16}
    p1d_groups = {i["intent_id"] for i in intents} | {
        f"p1d-quotation-{lang}-00-{n:02d}" for lang in ("en", "zh") for n in range(1, 9)
    }
    assert {row["snippet_group"] for row in supplement} <= p1d_groups
    _, again = build(p1d_dir, tokenizer=WordTokenizer())
    assert again["outputs"] == manifest["outputs"]
