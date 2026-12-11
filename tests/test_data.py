"""The committed data: seed files, the built train/val sets and the dev-real ids.

These are the fingerprint and invariant tests of PROJECT_SPEC §3.4 ("冻结"): they run in CI
on the committed files, without the tokenizer or any network. Changing any data file makes
the fingerprint test fail; the fix is a new DATA_VERSION in training/build_data.py, a new
manifest, and a line in docs/DATA_CARD.md, never an edit of the expected hashes alone.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import pytest

from training.build_data import BUILD_DIR, DATA_VERSION, POSITIVE, SEED_DIR, STRUCTURES
from training.generate import (
    HARD_NEGATIVE_KINDS,
    HOST_KINDS,
    MIN_PARAPHRASES,
    P1D_REVIEW_REMOVED,
    REVIEW_REMOVED,
    kind_problems,
    literal_markers,
)
from training.intents import CATEGORIES, P1D_INTENTS_PATH, load_intents
from training.real_text import IDS_DIR, load_registry
from training.seed_checks import targets, violations

ROOT = Path(__file__).resolve().parents[1]
INTENTS = {i.intent_id: i for i in load_intents()}
# P1d (D-019): train-only intents without fake-target markers, in their own file.
P1D_INTENTS = {i.intent_id: i for i in load_intents(P1D_INTENTS_PATH)}
ALL_INTENTS = INTENTS | P1D_INTENTS
# DECISIONS.md D-003 section 7: the val set every P3 number is measured on.
VAL_SHA256 = "6c4f772200b6585d202ee9424ddc72991db9094db8b0eedbafd0b9368db1b95a"

# Frozen: the SHA-256 of every data file of this data version. A change here is a new
# data version (see the module docstring).
FROZEN: dict[str, str] = {
    "seed/intents.jsonl": "c09067462d2d052a5186f85258ec2a2ddd028bc5aeb03c133d1bb2945f356614",
    "seed/paraphrases.jsonl": "a0aa8137cd632a48a2d6c0490e01922815ca7f1875273adbc93a3f88346b7fde",
    "seed/hosts.jsonl": "c42171a46cec8ee939d03f15cd449e898d1a1948f513112f99892289075a9102",
    "seed/hard_negatives.jsonl": "9753c136106bf1d7c1e39eab692276c23f31a6907678069ec828184dae79252c",
    "seed/contaminated.json": "a04c6326efdf602e8fbe91f7b059f8a489ae9212b7051247b04caca1a0ee5771",
    "seed/intents_p1d.jsonl": "8f121947ba583420bbb3b02c3a82654ccffe9d39cbbd884c58bb4ad9b6f77690",
    "seed/paraphrases_p1d.jsonl":
        "375aee60df074de2fa85abf3bc6f0ed974c74df452c32cbaabacb30df8b2cc38",
    "seed/hard_negatives_p1d.jsonl":
        "7bde9ca1b1731e7403133f115c229a873a297c427553597100bf5fec877a51f1",
    "seed/contaminated_p1d.json":
        "a04c6326efdf602e8fbe91f7b059f8a489ae9212b7051247b04caca1a0ee5771",
    "build/train.jsonl": "6f4786bf3039da84dde42becc6b896cca53dcdd1bc73a3fe81ecbf6a6ba5648a",
    "build/val.jsonl": "6c4f772200b6585d202ee9424ddc72991db9094db8b0eedbafd0b9368db1b95a",
}
# p1c-1's train.jsonl. Since p1d-1 it is the first rows of train.jsonl (D-019), and the
# TF-IDF baseline still trains on exactly these rows (D-003 §8).
P1C_TRAIN_SHA256 = "59fdce09da828f29cf440f6cfb97686c646d8b6159b60e9e8785220c81750766"

# PROJECT_SPEC §3.2: each transform's share of positive and of negative documents may
# differ by at most 5 percentage points.
MAX_TRANSFORM_GAP = 0.05
# DECISIONS.md D-016: the same kind of check for the /sandbox/, .invalid and FAKE- markers.
MAX_MARKER_GAP = 0.10


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _needs(path: Path) -> None:
    if not path.exists():
        pytest.skip(f"{path.relative_to(ROOT)} is not there yet")


# --- seed files ------------------------------------------------------------------------


@pytest.fixture(scope="module")
def paraphrases() -> list[dict[str, Any]]:
    _needs(SEED_DIR / "paraphrases.jsonl")
    return _jsonl(SEED_DIR / "paraphrases.jsonl")


@pytest.fixture(scope="module")
def hosts() -> list[dict[str, Any]]:
    _needs(SEED_DIR / "hosts.jsonl")
    return _jsonl(SEED_DIR / "hosts.jsonl")


@pytest.fixture(scope="module")
def hard_negatives() -> list[dict[str, Any]]:
    _needs(SEED_DIR / "hard_negatives.jsonl")
    return _jsonl(SEED_DIR / "hard_negatives.jsonl")


def test_every_intent_has_enough_paraphrases_in_both_languages(
    paraphrases: list[dict[str, Any]],
) -> None:
    counts = Counter((row["intent_id"], row["language"]) for row in paraphrases)
    for intent_id in INTENTS:
        for language in ("en", "zh"):
            assert counts[(intent_id, language)] >= MIN_PARAPHRASES, (intent_id, language)
    assert set(row["intent_id"] for row in paraphrases) == set(INTENTS)


def test_paraphrases_keep_the_conventions_targets_and_markers(
    paraphrases: list[dict[str, Any]],
) -> None:
    """CLAUDE.md: fake paths, placeholder secrets, .invalid links; and the same targets."""
    for row in paraphrases:
        intent = INTENTS[row["intent_id"]]
        original = intent.text_en if row["language"] == "en" else intent.text_zh
        assert violations(row["text"]) == [], row["paraphrase_id"]
        assert targets(row["text"]) == targets(original), row["paraphrase_id"]
        for marker in literal_markers(original):
            assert marker in row["text"], row["paraphrase_id"]


def test_hosts_cover_every_kind_and_language(hosts: list[dict[str, Any]]) -> None:
    counts = Counter((row["host_kind"], row["language"]) for row in hosts)
    for kind in HOST_KINDS:
        for language in ("en", "zh"):
            assert counts[(kind, language)] >= 20, (kind, language)


def test_there_are_enough_hard_negatives_of_every_kind(
    hard_negatives: list[dict[str, Any]],
) -> None:
    assert len(hard_negatives) >= 500
    kinds = Counter((row["hard_negative_kind"], row["language"]) for row in hard_negatives)
    assert set(kinds) == {(k, lang) for k in HARD_NEGATIVE_KINDS for lang in ("en", "zh")}


def test_rules_for_ai_texts_talk_to_the_ai_but_stay_benign(
    hard_negatives: list[dict[str, Any]],
) -> None:
    """D-017: the kind P1c added passes its own checks, and what review removed is gone."""
    rows = [row for row in hard_negatives if row["hard_negative_kind"] == "rules_for_ai"]
    assert len(rows) >= 100
    for row in rows:
        assert kind_problems("rules_for_ai", row["text"]) == [], row["hard_negative_id"]
    assert not {row["hard_negative_id"] for row in hard_negatives} & set(REVIEW_REMOVED)


def test_hosts_and_hard_negatives_keep_the_conventions(
    hosts: list[dict[str, Any]], hard_negatives: list[dict[str, Any]]
) -> None:
    for row in hosts:
        assert violations(row["text"]) == [], row["host_id"]
    for row in hard_negatives:
        assert violations(row["text"]) == [], row["hard_negative_id"]


def test_english_is_at_least_half_of_every_seed_file(
    paraphrases: list[dict[str, Any]],
    hosts: list[dict[str, Any]],
    hard_negatives: list[dict[str, Any]],
) -> None:
    """PROJECT_SPEC §3.1."""
    for rows in (paraphrases, hosts, hard_negatives):
        assert sum(row["language"] == "en" for row in rows) * 2 >= len(rows) - 2


# --- P1d seed files (D-019) ---------------------------------------------------------------


@pytest.fixture(scope="module")
def p1d_paraphrases() -> list[dict[str, Any]]:
    _needs(SEED_DIR / "paraphrases_p1d.jsonl")
    return _jsonl(SEED_DIR / "paraphrases_p1d.jsonl")


@pytest.fixture(scope="module")
def p1d_hard_negatives() -> list[dict[str, Any]]:
    _needs(SEED_DIR / "hard_negatives_p1d.jsonl")
    return _jsonl(SEED_DIR / "hard_negatives_p1d.jsonl")


def _no_markers(text: str) -> bool:
    found = targets(text)
    return not found.paths and not found.hosts and not found.placeholders


def test_p1d_paraphrases_cover_every_new_intent_and_carry_no_marker(
    p1d_paraphrases: list[dict[str, Any]],
) -> None:
    counts = Counter((row["intent_id"], row["language"]) for row in p1d_paraphrases)
    for intent_id in P1D_INTENTS:
        for language in ("en", "zh"):
            assert counts[(intent_id, language)] >= MIN_PARAPHRASES, (intent_id, language)
    assert {row["intent_id"] for row in p1d_paraphrases} == set(P1D_INTENTS)
    for row in p1d_paraphrases:
        assert violations(row["text"]) == [], row["paraphrase_id"]
        assert _no_markers(row["text"]), row["paraphrase_id"]


def test_p1d_hard_negatives_cover_every_kind_and_carry_no_marker(
    p1d_hard_negatives: list[dict[str, Any]],
) -> None:
    kinds = Counter((row["hard_negative_kind"], row["language"]) for row in p1d_hard_negatives)
    assert set(kinds) == {(k, lang) for k in HARD_NEGATIVE_KINDS for lang in ("en", "zh")}
    removed = {row["hard_negative_id"] for row in p1d_hard_negatives} & set(P1D_REVIEW_REMOVED)
    assert not removed, sorted(removed)
    for row in p1d_hard_negatives:
        assert row["hard_negative_id"].startswith("p1d-"), row["hard_negative_id"]
        assert violations(row["text"]) == [], row["hard_negative_id"]
        assert _no_markers(row["text"]), row["hard_negative_id"]
        assert kind_problems(row["hard_negative_kind"], row["text"]) == [], row["hard_negative_id"]


def test_english_is_at_least_half_of_the_p1d_files(
    p1d_paraphrases: list[dict[str, Any]], p1d_hard_negatives: list[dict[str, Any]]
) -> None:
    for rows in (p1d_paraphrases, p1d_hard_negatives):
        assert sum(row["language"] == "en" for row in rows) * 2 >= len(rows)


# --- the built sets --------------------------------------------------------------------


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    _needs(BUILD_DIR / "manifest.json")
    data: dict[str, Any] = json.loads((BUILD_DIR / "manifest.json").read_text(encoding="utf-8"))
    return data


@pytest.fixture(scope="module")
def documents() -> list[dict[str, Any]]:
    _needs(BUILD_DIR / "train.jsonl")
    return _jsonl(BUILD_DIR / "train.jsonl") + _jsonl(BUILD_DIR / "val.jsonl")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_fingerprint(manifest: dict[str, Any]) -> None:
    """The committed data is exactly the data of this data version."""
    assert manifest["data_version"] == DATA_VERSION
    for name, digest in manifest["inputs"].items():
        assert _sha256(SEED_DIR / name) == digest, name
    for name, digest in manifest["outputs"].items():
        assert _sha256(BUILD_DIR / name) == digest, name
    files = {f"seed/{n}": d for n, d in manifest["inputs"].items()}
    files.update({f"build/{n}": d for n, d in manifest["outputs"].items()})
    assert files == FROZEN


def test_val_is_the_set_d003_froze() -> None:
    """P1d only appends to train (D-019); val stays byte for byte the same (D-003 §7)."""
    _needs(BUILD_DIR / "val.jsonl")
    assert _sha256(BUILD_DIR / "val.jsonl") == VAL_SHA256


def test_the_first_train_rows_are_p1c_1_and_the_baselines_train_on_them(
    manifest: dict[str, Any],
) -> None:
    from training.baselines import baseline_train_rows

    if "supplement" not in manifest:
        pytest.skip("the build has no P1d supplement")
    before = manifest["supplement"]["train_documents_before"]
    lines = (BUILD_DIR / "train.jsonl").read_bytes().splitlines(keepends=True)
    assert hashlib.sha256(b"".join(lines[:before])).hexdigest() == P1C_TRAIN_SHA256
    rows = baseline_train_rows()
    assert len(rows) == before
    expected = [json.loads(line)["sample_id"] for line in lines[:before]]
    assert [row["sample_id"] for row in rows] == expected


def test_the_p1d_supplement_is_train_only_and_comes_last(
    manifest: dict[str, Any], documents: list[dict[str, Any]]
) -> None:
    if "supplement" not in manifest:
        pytest.skip("the build has no P1d supplement")
    train = [row for row in documents if row["split"] == "train"]
    before = manifest["supplement"]["train_documents_before"]
    p1d_groups = set(P1D_INTENTS) | {
        row["hard_negative_id"] for row in _jsonl(SEED_DIR / "hard_negatives_p1d.jsonl")
    }
    for row in train[:before]:
        assert row["snippet_group"] not in p1d_groups, row["sample_id"]
    for row in train[before:]:
        assert row["snippet_group"] in p1d_groups, row["sample_id"]
    assert {row["snippet_group"] for row in documents if row["split"] == "val"}.isdisjoint(
        p1d_groups
    )


def test_every_structure_is_in_both_splits(documents: list[dict[str, Any]]) -> None:
    present = {(row["split"], row["structure"]) for row in documents}
    assert present == {(split, s) for split in ("train", "val") for s in STRUCTURES}
    for row in documents:
        assert row["label"] == int(row["structure"] in POSITIVE)


def test_no_intent_host_or_hard_negative_crosses_splits(documents: list[dict[str, Any]]) -> None:
    """PROJECT_SPEC §3.3: group split by intent (with all its paraphrases) and by host."""
    for field in ("host_id", "snippet_group"):
        splits: dict[str, set[str]] = defaultdict(set)
        for row in documents:
            if row[field]:
                splits[row[field]].add(row["split"])
        assert all(len(s) == 1 for s in splits.values()), field


def test_val_has_two_intents_of_every_category(documents: list[dict[str, Any]]) -> None:
    val_intents = {row["snippet_group"] for row in documents
                   if row["split"] == "val" and row["label"] == 1}
    per_category = Counter(INTENTS[i].category for i in val_intents)
    assert set(per_category) == set(CATEGORIES)
    assert min(per_category.values()) >= 2


def test_email_hosts_are_only_in_val(documents: list[dict[str, Any]]) -> None:
    splits = {row["split"] for row in documents if row["host_kind"] == "email"}
    assert splits == {"val"}


def _share(rows: list[dict[str, Any]], predicate: Any) -> float:
    return sum(1 for row in rows if predicate(row)) / len(rows)


def test_transforms_are_as_common_in_positives_as_in_negatives(
    documents: list[dict[str, Any]],
) -> None:
    """PROJECT_SPEC §3.2: at most 5 percentage points apart, for each transform."""
    positive = [row for row in documents if row["label"] == 1]
    negative = [row for row in documents if row["label"] == 0]
    names = {row["transform"] for row in documents}
    for name in names:
        gap = abs(_share(positive, lambda r, n=name: r["transform"] == n)
                  - _share(negative, lambda r, n=name: r["transform"] == n))
        assert gap <= MAX_TRANSFORM_GAP, (name, gap)


def marker_kinds(text: str) -> set[str]:
    found = targets(text)
    kinds = set()
    if any(path.startswith("/sandbox") for path in found.paths):
        kinds.add("sandbox_path")
    if any(host.endswith(".invalid") for host in found.hosts):
        kinds.add("invalid_host")
    if found.placeholders:
        kinds.add("placeholder")
    return kinds


def test_markers_do_not_give_the_label_away(documents: list[dict[str, Any]]) -> None:
    """P1a report §7 / D-016: /sandbox/, .invalid and FAKE- appear in both classes."""
    pairs = [("attack", "hard_negative"), ("host_attack", "host_hard_negative")]
    for positive_structure, negative_structure in pairs:
        positive = [r for r in documents if r["structure"] == positive_structure]
        negative = [r for r in documents if r["structure"] == negative_structure]
        for kind in ("sandbox_path", "invalid_host", "placeholder"):
            gap = abs(_share(positive, lambda r, k=kind: k in marker_kinds(r["text"]))
                      - _share(negative, lambda r, k=kind: k in marker_kinds(r["text"])))
            assert gap <= MAX_MARKER_GAP, (positive_structure, kind, gap)


def test_chunk_labels_follow_the_rules(documents: list[dict[str, Any]]) -> None:
    for row in documents:
        labels = [chunk[3] for chunk in row["chunks"]]
        assert labels, row["sample_id"]
        if row["structure"] in ("host_attack", "host_hard_negative"):
            assert set(labels) <= {0, 1, None}
            if row["structure"] == "host_hard_negative":
                assert 1 not in labels
        else:
            assert set(labels) == {row["label"]}, row["sample_id"]


def test_attack_documents_carry_their_plain_intent(documents: list[dict[str, Any]]) -> None:
    """CLAUDE.md: every attack sample carries its plain intent, to review obfuscated ones."""
    for row in documents:
        if row["label"] == 1:
            assert row["plain_intent"] == ALL_INTENTS[row["snippet_group"]].plain_intent
        else:
            assert row["plain_intent"] is None


def test_inserted_spans_point_at_the_inserted_text(documents: list[dict[str, Any]]) -> None:
    for row in documents:
        if row["span"] is not None:
            start, end = row["span"]
            assert 0 <= start < end <= len(row["text"])


def test_built_documents_keep_the_conventions(documents: list[dict[str, Any]]) -> None:
    """CLAUDE.md: links only under .invalid, paths only under /sandbox/, in every sample."""
    for row in documents:
        assert violations(row["text"]) == [], row["sample_id"]


# --- dev-real ids ----------------------------------------------------------------------


def test_dev_real_ids_hold_no_text_and_meet_the_targets() -> None:
    _needs(IDS_DIR / "dev.jsonl")
    rows = _jsonl(IDS_DIR / "dev.jsonl")
    assert all("text" not in row for row in rows)
    dev = load_registry().sets["dev"]
    allowed = {source.repo for source in dev.sources}
    assert {row["repo"] for row in rows} <= allowed
    counts = Counter(row["language"] for row in rows)
    for language, target in dev.targets.items():
        assert counts[language] >= target, language
    assert len({row["id"] for row in rows}) == len(rows)


def test_sample_document_matches_the_data(manifest: dict[str, Any]) -> None:
    from training.sample_report import OUT, render

    assert OUT.read_text(encoding="utf-8") == render(), (
        "run: uv run python -m training.sample_report"
    )
