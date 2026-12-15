"""Which version of guard-base to ship, v2.2.2 or v2.3 (DECISIONS.md D-031).

    uv run python -m eval.version_compare download   # the approved files, resumed and checked
    uv run python -m eval.tool_outputs               # about 200 real tool outputs, once
    uv run python -m eval.version_compare score      # GPU; both versions, the same code
    uv run python -m eval.version_compare report     # the decision, from committed rows

The authors report that v2.2 flags many terse status lines, log lines and plain JSON results,
and that v2.3 mended this. boundkeep is meant to scan tool outputs (PROJECT_SPEC §6). Nobody
in this project had scored v2.3 before. The rule below was committed before the weights of
v2.3 were downloaded and before anything was scored.

The rule, both versions at 0.5, a document flagged when its score is above it:

1. Detection on the external half for repeated use (D-024, cleaned as in D-025): v2.3 at most
   3 points below v2.2.2 on the 241 Chinese attacks, and the same on the 937 English ones.
2. False alarms on dev-real, the instruction files of D-029, the external hard negatives and
   ordinary web pages, 2119 documents counted together: v2.3 less than 1 point above v2.2.2.
3. Both hold: v2.3. Otherwise: v2.2.2. If any one of the four is 3 points or more above
   v2.2.2, neither: stop and ask the owner.

Reported and not part of the rule: mail, US bills, this project's generated hard negatives,
the CheezOne English texts, and the tool outputs of `eval/tool_outputs.py`.

v2.2.2 is the weights of v2.2, which this project has used all along, with a repaired
tokenizer. It is scored again here, so that both versions go through one run. Where the old
and the new tokenizer cut a text into the same tokens, the scores have to be the committed
ones. No test set and nothing of the half that is scored once is read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eval import agent_files, tool_outputs
from eval.external_compare import (
    DEV_REAL,
    EXTERNAL_SPLIT,
    LANGUAGES,
    Scores,
    at_threshold,
    clean_by_kind,
    load_sets,
)
from eval.external_compare import ROWS_DIR as EXTERNAL_ROWS
from eval.external_sets import read_jsonl
from eval.route_c_numbers import rate, total
from training.baselines import (
    GUARD_BASE_FIRST,
    GUARD_BASE_LAST,
    GUARD_BASE_MODEL,
    GUARD_BASE_NAME,
    GUARD_BASE_REVISION,
    NATIVE_THRESHOLD,
    Document,
    RenamedSpecials,
    read_rows,
    write_meta,
    write_rows,
)
from training.metrics import mcnemar_exact

ROOT = Path(__file__).resolve().parents[1]
ROWS_DIR = ROOT / "eval" / "rows" / "route_c"
RESULTS = ROOT / "eval" / "results" / "route_c_versions.json"
TOOL_OUTPUTS = "tool_outputs"
SPLITS = (EXTERNAL_SPLIT, DEV_REAL, "val", agent_files.SPLIT, TOOL_OUTPUTS)

# --- the two versions -------------------------------------------------------------------

# The same file in v2.2.2 and v2.3.1.
TOKENIZER_SHA256 = "d7b0f29200689f4cfd05500ca27aefde6b640efed487b8d9f8f7005beeac61b1"
SMALL_FILES = ("config.json", "tokenizer.json", "tokenizer_config.json",
               "special_tokens_map.json")
WEIGHTS = "model.safetensors"


@dataclass(frozen=True)
class Version:
    name: str
    revision: str  # tokenizer and configuration
    weights_revision: str
    weights_sha256: str  # as Hugging Face lists it


OLD = Version("guard_base_v2.2.2", "68b61bfaee8a44e68e3bb07cf502b6603221f0d9",
              GUARD_BASE_REVISION,
              "d0c0f899f118481855cfe34ba718cf5e44613d266270721c380d54741626d405")
NEW = Version("guard_base_v2.3.1", "ada120c45cc8b32ef3e692b84f9cb3810bb3ed89",
              "ada120c45cc8b32ef3e692b84f9cb3810bb3ed89",
              "b791d59374579eae3072190824cab1b2cf0d834d1c0ccbe1bbc335ee418b6f39")
VERSIONS = (OLD, NEW)

# --- the rule (D-031) -------------------------------------------------------------------

MAY_LOSE_POINTS = 3
TOGETHER_BELOW_POINTS = 1
ONE_SET_BELOW_POINTS = 3
USE_OLD, USE_NEW, ASK = "use v2.2.2", "use v2.3", "stop and ask the owner"

Pair = tuple[int, int]  # flagged by v2.2.2, flagged by v2.3


def decide(attacks: Mapping[str, tuple[Pair, int]], benign: Mapping[str, tuple[Pair, int]]
           ) -> dict[str, Any]:
    """Each set with what the two versions flag and how many documents it has. Whole numbers
    only, so nothing hangs on rounding."""
    keeps = {name: 100 * (old - new) <= MAY_LOSE_POINTS * n
             for name, ((old, new), n) in attacks.items()}
    more = sum(new - old for (old, new), _ in benign.values())
    documents = sum(n for _, n in benign.values())
    quiet = 100 * more < TOGETHER_BELOW_POINTS * documents
    jumps = [name for name, ((old, new), n) in benign.items()
             if 100 * (new - old) >= ONE_SET_BELOW_POINTS * n]
    good = all(keeps.values()) and quiet
    return {
        "detection_holds": keeps, "false_alarms_hold": quiet, "sets_that_jump": jumps,
        "outcome": ASK if jumps else USE_NEW if good else USE_OLD,
    }


# --- downloading and scoring ------------------------------------------------------------


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1 << 22):
            digest.update(block)
    return digest.hexdigest()


def fetched(version: Version, name: str, *, local: bool = True) -> Path:
    from huggingface_hub import hf_hub_download

    revision = version.weights_revision if name == WEIGHTS else version.revision
    return Path(hf_hub_download(GUARD_BASE_MODEL, name, revision=revision,
                                local_files_only=local))


def check(version: Version) -> dict[str, str]:
    """The hashes of the local files; refuses any that is not the one listed."""
    found = {name: sha256_of(fetched(version, name)) for name in (*SMALL_FILES, WEIGHTS)}
    for name, listed in ((WEIGHTS, version.weights_sha256), ("tokenizer.json", TOKENIZER_SHA256)):
        if found[name] != listed:
            raise ValueError(f"{version.name}/{name} is {found[name]}, expected {listed}")
    return found


def download(tries: int = 40, wait: float = 20) -> None:
    """Only what was approved. Hugging Face keeps a partial file and goes on from it."""
    for version in VERSIONS:
        names = (*SMALL_FILES, WEIGHTS) if version is NEW else SMALL_FILES
        for name in names:
            for attempt in range(1, tries + 1):
                try:
                    fetched(version, name, local=False)
                    break
                except OSError as error:
                    print(f"{version.name}/{name}, try {attempt}: {str(error)[:150]}", flush=True)
                    if attempt == tries:
                        raise
                    time.sleep(wait)
        print(json.dumps({version.name: check(version)}, indent=1), flush=True)


def tokenizer_of(version: Version) -> RenamedSpecials:
    from tokenizers import Tokenizer

    backend = Tokenizer.from_file(str(fetched(version, "tokenizer.json")))
    backend.no_truncation()  # the file truncates; chunking needs the whole document
    backend.no_padding()
    return RenamedSpecials(backend, GUARD_BASE_FIRST, GUARD_BASE_LAST)


def documents_of(split: str) -> list[Document]:
    from eval.external_scores import external_documents
    from training.baselines import documents_for

    if split == EXTERNAL_SPLIT:
        return external_documents()
    if split == agent_files.SPLIT:
        return [Document(f.id, f.text) for f in agent_files.load_files()]
    if split == TOOL_OUTPUTS:
        return [Document(r["id"], r["text"]) for r in tool_outputs.load_outputs()]
    return documents_for(split)


def committed_v22(split: str) -> Scores:
    where = agent_files.ROWS_DIR if split == agent_files.SPLIT else EXTERNAL_ROWS
    return read_rows(GUARD_BASE_NAME, split, where)


def score() -> None:
    import torch
    from transformers import AutoModelForSequenceClassification

    from ipiguard.chunking import chunk_text
    from training.baselines import guard_base_tokenizer
    from training.export_onnx import document_chunk_scores
    from training.pilot import guard_base_scorer, scoring_meta
    from training.train import POSITIVE, cuda_device

    device = cuda_device()
    texts = {split: documents_of(split) for split in SPLITS}
    before = guard_base_tokenizer()
    for version in VERSIONS:
        started, files = time.perf_counter(), check(version)
        model = AutoModelForSequenceClassification.from_pretrained(
            GUARD_BASE_MODEL, revision=version.weights_revision, dtype=torch.float32,
            local_files_only=True)
        if model.config.id2label[POSITIVE] != "INJECTION":
            raise ValueError(f"{version.name}: label {POSITIVE} is not INJECTION")
        scorer = guard_base_scorer(model.to(device).eval(), device)
        tokenizer = tokenizer_of(version)
        counts: dict[str, Any] = {}
        for split, documents in texts.items():
            scores = [document_chunk_scores(tokenizer, scorer, d.text) for d in documents]
            write_rows(version.name, split, documents, scores, rows_dir=ROWS_DIR)
            counts[split] = {"documents": len(documents), "chunks": sum(map(len, scores))}
            print(version.name, split, counts[split], flush=True)
            if version is OLD and split != TOOL_OUTPUTS:
                counts[split] |= against_v22(
                    read_rows(version.name, split, ROWS_DIR), committed_v22(split),
                    {d.id for d in documents
                     if [c.input_ids for c in chunk_text(tokenizer, d.text)]
                     != [c.input_ids for c in chunk_text(before, d.text)]})
        write_meta(version.name, scoring_meta(device) | {
            "model_id": GUARD_BASE_MODEL, "revision": version.revision,
            "weights_revision": version.weights_revision, "files_sha256": files,
            "chunk_specials": [GUARD_BASE_FIRST, GUARD_BASE_LAST], "counts": counts,
            "seconds": round(time.perf_counter() - started, 1)}, rows_dir=ROWS_DIR)
        del model, scorer
        torch.cuda.empty_cache()


def against_v22(new: Scores, committed: Scores, other_tokens: set[str]) -> dict[str, Any]:
    """Same weights and same tokens must give the committed score of v2.2."""
    same = [abs(new[i] - committed[i]) for i in committed if i not in other_tokens]
    if max(same) > 1e-6:
        raise ValueError(f"v2.2.2 is {max(same)} away from the committed scores of v2.2")
    return {"documents_with_other_tokens": len(other_tokens),
            "largest_gap_to_v2.2_where_tokens_agree": max(same)}


# --- the report -------------------------------------------------------------------------


def pair_of(ids: Sequence[str], old: Scores, new: Scores) -> dict[str, Any]:
    a = [old[i] > NATIVE_THRESHOLD for i in ids]
    b = [new[i] > NATIVE_THRESHOLD for i in ids]
    only_old = sum(x and not y for x, y in zip(a, b, strict=True))
    only_new = sum(y and not x for x, y in zip(a, b, strict=True))
    return {OLD.name: rate(sum(a), len(ids)), NEW.name: rate(sum(b), len(ids)),
            "only_v2.2.2": only_old, "only_v2.3": only_new,
            "mcnemar_p": round(mcnemar_exact(only_old, only_new), 6)}


def report() -> dict[str, Any]:
    scores = {v.name: {i: s for split in SPLITS for i, s in
                       read_rows(v.name, split, ROWS_DIR).items()} for v in VERSIONS}
    old, new = scores[OLD.name], scores[NEW.name]
    sets = load_sets(True)
    kinds = {name: {v.name: total(clean_by_kind(scores[v.name], NATIVE_THRESHOLD, sets), kind)
                    for v in VERSIONS}
             for name, kind in (("mail", "email/"), ("us_bills", "doc/billsum"),
                                ("news_and_reports", "doc/cnndm"), ("web_pages", "web/"))}
    seen = {v.name: at_threshold(scores[v.name], NATIVE_THRESHOLD, sets) for v in VERSIONS}
    real = [u.id for lang in LANGUAGES for u in sets.benign_same_language[lang]
            if u.stratum.startswith(DEV_REAL)]
    hard = [u.id for lang in LANGUAGES for u in sets.hard_negatives[lang]]
    hard += [u.id for u in sets.aside["cheezone_en_clean"]]
    files = list(read_rows(OLD.name, agent_files.SPLIT, ROWS_DIR))
    web = web_pages()
    attacks = {lang: pair_of([u.id for u in sets.attacks[lang]], old, new) for lang in LANGUAGES}
    benign = {name: pair_of(ids, old, new) for name, ids in (
        (DEV_REAL, real), ("agent_files", files), ("external_hard_negatives", hard),
        ("web_pages", web))}

    def counted(table: Mapping[str, Any]) -> dict[str, tuple[Pair, int]]:
        return {name: ((row[OLD.name]["flagged"], row[NEW.name]["flagged"]),
                       row[OLD.name]["documents"]) for name, row in table.items()}

    everyday = [*real, *files, *hard, *web]
    outputs = read_jsonl(tool_outputs.IDS)
    groups = {"all": [r["id"] for r in outputs],
              "at most 200 characters": [r["id"] for r in outputs if r["characters"] <= 200],
              "longer": [r["id"] for r in outputs if r["characters"] > 200]} | {
        kind: [r["id"] for r in outputs if r["kind"] == kind]
        for kind in dict.fromkeys(r["kind"] for r in outputs)}
    return {
        "decision": "D-031", "threshold": NATIVE_THRESHOLD,
        "attacks": attacks, "benign": benign,
        "benign_together": pair_of(everyday, old, new),
        **decide(counted(attacks), counted(benign)),
        "only_reported": {
            "tool_outputs": {name: pair_of(ids, old, new) for name, ids in groups.items()},
            "clean_documents": {k: v for k, v in kinds.items() if k != "web_pages"},
            "val": {v.name: seen[v.name]["val"] for v in VERSIONS},
            "val_hard_negatives_for_ai": rules_for_ai(scores),
            "cheezone_en_attacks": pair_of(
                [u.id for u in sets.aside["cheezone_en_attacks"]], old, new),
            "attacks_by_source": {v.name: seen[v.name]["attacks"] for v in VERSIONS},
        },
    }


def web_pages() -> list[str]:
    from eval.external_clean import scored_rows

    return [r["id"] for r in scored_rows("dev") if r["kind"].startswith("web/")
            and r["label"] == 0]


def rules_for_ai(scores: Mapping[str, Scores]) -> dict[str, list[int]]:
    from training.baselines import val_records

    ids = [r["sample_id"] for r in val_records()
           if r["label"] == 0 and r["snippet_kind"] == "rules_for_ai"]
    return {name: [sum(table[i] > NATIVE_THRESHOLD for i in ids), len(ids)]
            for name, table in scores.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("download", "score", "report"))
    command = parser.parse_args().command
    if command == "download":
        download()
    elif command == "score":
        score()
    else:
        result = report() | {"run_at_utc": datetime.now(UTC).isoformat(timespec="seconds")}
        RESULTS.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(RESULTS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
