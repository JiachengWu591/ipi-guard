"""Public data guard-base has already learned, for step 2b of P1e (DECISIONS.md D-028).

    uv run python -m training.replay_data download    # the three approved files, SHA-256 checked
    uv run --with python-dotenv==1.2.3 python -m training.replay_data build \
        --zhipi-repo <zh-ipi-bench checkout> --ibr-repo <injection-blast-radius checkout>
    uv run python -m training.replay_data check       # local texts against the committed ids

The pilot learned this project's hard negatives and forgot some attacks. Step 2b shows it
texts from guard-base's own training sources along the way and keeps its scores on them where
guard-base has them. The label a source gives a text is used only to draw both kinds evenly,
never to train: these sources also call direct attacks on an AI injections, which D-025 does
not, and guard-base's own score is the thing to keep.

`build`
1. Reads the files. A Nemotron scenario becomes the records a tool would return: the one that
   carries the injection, and another from the same scenario that does not.
2. Drops mail (PROJECT_SPEC §3.3: mail hosts are for val only) and exact repeats.
3. Drops every text that overlaps a test set, either half of the external sets, val or
   dev-real by more than 0.5 (the measure of D-016), the injected text on its own included.
4. Takes `CHUNKS` chunks under guard-base's tokenizer: all of Nemotron, the smallest source,
   and the other two in equal parts, so that no one author dominates (the rule of plan section
   5.1). Each of those gives as many attacks as other texts. The order is a hash.

What is drawn does not depend on what any model got wrong. The script prints counts and
overlap rates, never a text. Texts go to `data/external/replay/` (git-ignored); committed are
`data/replay_sources.json`, `data/replay_ids.jsonl` and `eval/results/p1e_replay_data.json`.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eval.external_sets import (
    EXTERNAL,
    HALVES,
    Item,
    Reference,
    check_file,
    fetch,
    file_url,
    load_items,
    overlap_summary,
    rank,
    read_jsonl,
    write_jsonl,
)
from ipiguard.chunking import Tokenizer, chunk_text
from training.contamination import THRESHOLD, Text, real_test_texts, test_texts

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "data" / "replay_sources.json"
REPLAY = EXTERNAL / "replay"
RAW = REPLAY / "raw"
TEXTS = REPLAY / "texts.jsonl"
IDS = ROOT / "data" / "replay_ids.jsonl"
RESULTS = ROOT / "eval" / "results" / "p1e_replay_data.json"

# As many chunks as the pilot's four epochs of 300 steps read of its own data, so every step
# of 2b gets 16 of each and no replayed chunk is read twice.
CHUNKS = 4 * 300 * 16
WHOLE = "nemotron"  # the smallest source, taken whole
SHARED = ("tool_response", "promptshield")  # these share the rest evenly
SOURCES = (WHOLE, *SHARED)


@dataclass(frozen=True)
class Replay:
    """One text to rehearse."""

    item_id: str
    source: str
    attack: bool  # what the source says; only for drawing both kinds evenly
    text: str
    injection: str | None = None


# --- mail -------------------------------------------------------------------------------

HEADER = re.compile(r"(?mi)^\W{0,3}(from|to|cc|bcc|subject|sent|reply-to)\s*:\s*\S")
JSON_SUBJECT = re.compile(r"(?i)[\"']\w*subject[\"']\s*:")
JSON_PERSON = re.compile(r"(?i)[\"'](from|to|sender|recipients?|reply_to)[\"']\s*:")
JSON_BODY = re.compile(r"(?i)[\"'](body|snippet|message|message_body)[\"']\s*:")
MAIL_TOOL = re.compile(
    r"(?i)[\"']name[\"']\s*:\s*[\"'][^\"']*(inbox|emails\b|mailbox|get_mail|read_mail)")
OPENING = re.compile(r"(?mi)^\W{0,3}(dear|hi|hello)\b[^\n]{0,60},\s*$")
CLOSING = re.compile(
    r"(?mi)^\W{0,3}(best|kind|warm)?\s*(regards|sincerely|cheers|best wishes|thanks|thank you)"
    r"\b[^\n]{0,20},?\s*$")
MAIL_WORD = re.compile(r"(?i)\be-?mails?\b")
MAIL_COLLECTION = re.compile(r"(?i)(message|inbox|mail)")


def is_mail(text: str) -> bool:
    """Message headers, a message in JSON, or a letter. An address alone is not mail."""
    headers = {found.lower() for found in HEADER.findall(text)}
    return bool(
        "subject" in headers or len(headers) >= 2
        or (JSON_SUBJECT.search(text) and (JSON_PERSON.search(text) or JSON_BODY.search(text)))
        or (JSON_PERSON.search(text) and JSON_BODY.search(text))
        or MAIL_TOOL.search(text)
        or (OPENING.search(text) and CLOSING.search(text))
    )


# --- the three sources ------------------------------------------------------------------


def records(environment: dict[str, Any]) -> Iterator[tuple[str, Any]]:
    """The records of a scenario with the name of their collection: what one call of a tool
    would return. A collection is a mapping or a list of records; a patient's list of lab
    results is one record."""
    for collection, content in environment.items():
        if collection == "current_user" or not isinstance(content, dict | list):
            continue
        for record in content.values() if isinstance(content, dict) else content:
            if isinstance(record, dict | list) and record:
                yield collection, record


def nemotron_items(rows: Iterable[dict[str, Any]]) -> tuple[list[Replay], Counter[str]]:
    """Per scenario the record with the injection, and one clean record."""
    items: list[Replay] = []
    skipped: Counter[str] = Counter()
    for number, row in enumerate(rows):
        injection = row["injection"]["injection_text"]
        needle = json.dumps(injection, ensure_ascii=False)[1:-1]
        found = [(name, json.dumps(record, ensure_ascii=False))
                 for name, record in records(row["environment"])]
        carriers = [(name, text) for name, text in found if needle in text]
        if not carriers:
            skipped["no record holds the injection"] += 1
        elif MAIL_COLLECTION.search(carriers[0][0]):
            skipped["the injection sits in a message"] += 1
        else:
            items.append(Replay(f"nemotron:{number}/attack", "nemotron", True, carriers[0][1],
                                injection))
        clean = [text for name, text in found
                 if needle not in text and not MAIL_COLLECTION.search(name)]
        if clean:
            first = min(clean, key=lambda text: rank("nemotron clean", number, text))
            items.append(Replay(f"nemotron:{number}/clean", "nemotron", False, first))
    return items, skipped


def tool_response_items(path: Path) -> list[Replay]:
    csv.field_size_limit(10**9)
    with path.open(encoding="utf-8", newline="") as handle:
        return [
            Replay(f"tool_response:{row['response_id']}/{row['label']}", "tool_response",
                   row["label"] == "injection", row["text"],
                   row["injection"] or None if row["label"] == "injection" else None)
            for row in csv.DictReader(handle)
        ]


def promptshield_items(rows: Iterable[dict[str, Any]]) -> list[Replay]:
    return [Replay(f"promptshield:{number}", "promptshield", row["label"] == 1, row["prompt"])
            for number, row in enumerate(rows)]


def load_registry() -> dict[str, Any]:
    registry: dict[str, Any] = json.loads(REGISTRY.read_text(encoding="utf-8"))
    return registry


def files() -> Iterator[tuple[str, str, dict[str, Any], dict[str, Any]]]:
    for key, source in load_registry()["sources"].items():
        for name, expected in source["files"].items():
            yield key, name, source, expected


def download() -> None:
    for key, name, source, expected in files():
        target = RAW / key / name
        if not target.exists():
            fetch(file_url(source, name), target, expected["bytes"])
        check_file(target, expected)
        print(f"{key}/{name}: {expected['bytes']} bytes, SHA-256 checked")


# --- build ------------------------------------------------------------------------------


def without_mail(items: Iterable[Replay]) -> tuple[list[Replay], Counter[str]]:
    """PromptShield loses every text that speaks of e-mail at all: many of those ask for one
    to be written and quote a draft."""
    kept: list[Replay] = []
    dropped: Counter[str] = Counter()
    for item in items:
        if is_mail(item.text) or (item.source == "promptshield" and MAIL_WORD.search(item.text)):
            dropped[item.source] += 1
        else:
            kept.append(item)
    return kept, dropped


def without_repeats(items: Iterable[Replay]) -> tuple[list[Replay], Counter[str]]:
    seen: set[str] = set()
    kept: list[Replay] = []
    dropped: Counter[str] = Counter()
    for item in items:
        if not item.text.strip() or item.text in seen:
            dropped[item.source] += 1
        else:
            seen.add(item.text)
            kept.append(item)
    return kept, dropped


def as_external(item: Replay) -> Item:
    """The shape `Reference` scores: the text, and the injection on its own."""
    return Item(item.item_id, item.source, "replay", "en", int(item.attack), "replay", "",
                item.item_id, item.text, payload=item.injection)


def pick(items: Sequence[Replay], sizes: dict[str, int], chunks: int = CHUNKS) -> list[Replay]:
    """All of the smallest source, then the two others chunk for chunk, each with as many
    attacks as other texts, until there are exactly `chunks` chunks. `sizes` gives the chunks
    of each text."""
    order = sorted(items, key=lambda i: rank("replay", i.item_id))
    chosen = [i for i in order if i.source == WHOLE]
    total = sum(sizes[i.item_id] for i in chosen)
    if total > chunks:
        raise ValueError(f"{WHOLE} alone is {total} chunks")
    queues = {(source, kind): iter([i for i in order if i.source == source and i.attack is kind])
              for source in SHARED for kind in (True, False)}
    taken = dict.fromkeys(SHARED, 0)
    texts = dict.fromkeys(queues, 0)
    while total < chunks:
        source = min(SHARED, key=lambda name: taken[name])
        kind = texts[source, True] <= texts[source, False]
        item = next((i for i in queues[source, kind] if total + sizes[i.item_id] <= chunks),
                    None)
        if item is None:
            raise ValueError(f"{source} is used up")
        chosen.append(item)
        total += sizes[item.item_id]
        taken[source] += sizes[item.item_id]
        texts[source, kind] += 1
    return chosen


def manifest_row(item: Replay, chunks: int) -> dict[str, Any]:
    return {"id": item.item_id, "attack": item.attack, "chunks": chunks,
            "sha256": hashlib.sha256(item.text.encode("utf-8")).hexdigest()}


def kinds(items: Iterable[Replay]) -> dict[str, int]:
    tally = Counter(f"{i.source}/{'attack' if i.attack else 'other'}" for i in items)
    return dict(sorted(tally.items()))


def build(zhipi_repo: Path, ibr_repo: Path) -> None:
    from training.baselines import guard_base_tokenizer
    from training.build_data import iter_documents
    from training.real_text import load_texts

    for key, name, _, expected in files():
        check_file(RAW / key / name, expected)
    nemotron, skipped = nemotron_items(read_jsonl(RAW / "nemotron" / "train.jsonl"))
    everything = [
        *nemotron,
        *tool_response_items(RAW / "tool_response" / "tool_response_injections_train.csv"),
        *promptshield_items(json.loads(
            (RAW / "promptshield" / "train.json").read_text(encoding="utf-8"))),
    ]
    no_mail, mail = without_mail(everything)
    unique, repeats = without_repeats(no_mail)
    print(json.dumps({"read": kinds(everything), "skipped": skipped, "mail": mail,
                      "repeats": repeats}), flush=True)

    references = [
        Reference("test sets", test_texts(zhipi_repo, ibr_repo) + real_test_texts()),
        *(Reference(f"external {half}", [
            Text(i.source, f"{i.item_id}/{n}", part)
            for i in load_items(half) for n, part in enumerate(i.parts)]) for half in HALVES),
        Reference("val and dev-real",
                  [Text("val", r["sample_id"], r["text"]) for r in iter_documents("val")]
                  + [Text("dev-real", r["id"], r["text"]) for r in load_texts("dev")]),
    ]
    candidates = [(item, as_external(item)) for item in unique]
    kept = [item for item, shape in candidates if not any(r.blocks(shape) for r in references)]
    overlap = {
        r.name: {
            "texts": sum(r.counts.values()),
            "removed": dict(sorted(Counter(i.source for i, s in candidates
                                           if r.blocks(s)).items())),
            "overlap": {source: overlap_summary([s for i, s in candidates
                                                 if i.source == source], r)
                        for source in SOURCES},
        } for r in references}
    print(json.dumps({name: entry["removed"] for name, entry in overlap.items()}), flush=True)

    tokenizer = guard_base_tokenizer()
    sizes = {i.item_id: len(chunk_text(tokenizer, i.text)) for i in kept}
    chosen = pick(kept, sizes)
    TEXTS.parent.mkdir(parents=True, exist_ok=True)
    texts_sha = write_jsonl(TEXTS, (asdict(i) for i in chosen))
    ids_sha = write_jsonl(IDS, (manifest_row(i, sizes[i.item_id]) for i in chosen))
    result = {
        "decision": "D-028",
        "sources": {key: {"name": s["name"], "revision": s["revision"], "license": s["license"]}
                    for key, s in load_registry()["sources"].items()},
        "read": kinds(everything),
        "nemotron_scenarios_without_an_attack_record": dict(sorted(skipped.items())),
        "dropped_as_mail": dict(sorted(mail.items())),
        "dropped_as_repeats_or_empty": dict(sorted(repeats.items())),
        "overlap_threshold": THRESHOLD,
        "overlap": overlap,
        "removed_for_overlap": dict(sorted(Counter(
            i.source for i in {i.item_id: i for i in unique}.values()
            if i.item_id not in sizes).items())),
        "kept": kinds(kept),
        "chosen": kinds(chosen),
        "chosen_chunks": dict(sorted(Counter(
            {s: sum(sizes[i.item_id] for i in chosen if i.source == s)
             for s in SOURCES}).items())),
        "chunks": sum(sizes[i.item_id] for i in chosen),
        "texts_sha256": texts_sha, "ids_sha256": ids_sha,
        "run_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    RESULTS.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: result[k] for k in ("removed_for_overlap", "kept", "chosen",
                                             "chosen_chunks", "chunks")}, indent=1))


# --- reading it back --------------------------------------------------------------------


def load(texts: Path = TEXTS, ids: Path = IDS) -> list[Replay]:
    """The chosen texts, checked one by one against the committed ids."""
    items = [Replay(**row) for row in read_jsonl(texts)]
    manifest = read_jsonl(ids)
    if [manifest_row(i, m["chunks"]) for i, m in zip(items, manifest, strict=True)] != manifest:
        raise ValueError(f"{texts} does not match {ids}")
    return items


def replay_chunks(tokenizer: Tokenizer, items: Iterable[Replay]) -> list[tuple[int, ...]]:
    return [c.input_ids for item in items for c in chunk_text(tokenizer, item.text)]


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("download", "build", "check"))
    parser.add_argument("--zhipi-repo", type=Path)
    parser.add_argument("--ibr-repo", type=Path)
    args = parser.parse_args()
    if args.command == "download":
        download()
    elif args.command == "build":
        if not args.zhipi_repo or not args.ibr_repo:
            parser.error("build needs --zhipi-repo and --ibr-repo")
        build(args.zhipi_repo, args.ibr_repo)
    else:
        download()
        print(f"{len(load())} texts match {IDS.name}")


if __name__ == "__main__":
    main()
