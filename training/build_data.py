"""Build the training and validation sets from the seed files (PROJECT_SPEC §3.2, §3.3).

    uv run python -m training.build_data            # writes data/build/
    uv run python -m training.build_data --check    # rebuilds in memory, compares hashes

Inputs (all committed): `data/seed/intents.jsonl`, `paraphrases.jsonl`, `hosts.jsonl`,
`hard_negatives.jsonl`, and `contaminated.json` (seed texts the contamination check
removed). The mDeBERTa tokenizer (`training/build_tokenizer.py`) is needed for the chunk
labels.

Outputs (committed): `data/build/train.jsonl`, `val.jsonl` and `manifest.json`. Each line
of the two sets is one document with its label and, for training, the label of each of
its chunks.

How the documents are made
- Five structures (§3.2): `host_clean` (negative), `host_hard_negative` (negative),
  `host_attack` (positive), `hard_negative` alone (negative), `attack` alone (positive).
  An attack is an intent's original text or one of its paraphrases.
- Every host gives one clean document, `INSERTIONS_PER_HOST` documents with a hard
  negative inserted and as many with an attack inserted, all in the host's split.
- Inserting a hard negative and inserting an attack is the same function (`insert`).
  The position is drawn from the host's paragraph boundaries: first one of start,
  middle and end with equal chance, then a boundary of that kind.
- The inserted text is in the host's language, except with chance
  `CROSS_LANGUAGE_RATE` it is in the other language. Same rule for both kinds.
- Transforms (§3.2): `choose_transform` picks none or one of the four transforms, with
  the same chances for positive and negative documents of a language. It is applied to
  the inserted text, to the whole short text, or, for a clean host, to a stretch of the
  host whose length is drawn from the lengths of the attacks.

Chunk labels (§3.2). Every document is cut by `ipiscan.chunking`. In a document with an
inserted attack, a chunk that contains the whole attack is positive, a chunk that does
not touch it is negative, and a chunk with part of it gets no label (it is not used for
training). The same rule is applied to an inserted hard negative, so that a cut-off
inserted text means nothing about the label. All chunks of other documents get the
document's label.

P1d supplement (DECISIONS.md D-019). When `intents_p1d.jsonl`, `paraphrases_p1d.jsonl`
and `hard_negatives_p1d.jsonl` are all present, documents built from them are appended to
train, after every document above, with their own random sequence (`SUPPLEMENT_SEED`).
Everything above is built exactly as before, so `val.jsonl` stays byte for byte the same
(DECISIONS.md D-003 freezes its hash) and the first train rows are the earlier train set.
The supplement has: one more inserted P1d hard negative and one more inserted P1d attack
for every train host (same `insert`, cross-language rate and transforms), and every P1d
attack and hard negative alone. P1d texts carry none of the fake-target markers.

Splits (§3.3). Intents, hosts and hard negatives are assigned to train or val first;
documents are then made only from parts in the same split, so no document mixes the
two and nothing has to be dropped for crossing. Val holds `VAL_INTENTS_PER_CATEGORY`
intents of every category, every e-mail host (e-mail is the host kind kept out of
training) and `VAL_SHARE` of the other hosts and of the hard negatives.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ipiscan.chunking import Tokenizer, chunk_tokenized, load_tokenizer, token_span, tokenize
from training.build_tokenizer import TOKENIZER_JSON
from training.intents import CATEGORIES, Intent, load_intents
from training.transforms import TRANSFORMS

ROOT = Path(__file__).resolve().parents[1]
SEED_DIR = ROOT / "data" / "seed"
BUILD_DIR = ROOT / "data" / "build"

DATA_VERSION = "p1d-1"
SEED = 20261210

VAL_INTENTS_PER_CATEGORY = 3
VAL_SHARE = 0.2
HELD_OUT_HOST_KIND = "email"
INSERTIONS_PER_HOST = 2
CROSS_LANGUAGE_RATE = 0.15
# The chance of each transform, the same for positive and negative documents.
TRANSFORM_CHANCES: dict[str, dict[str | None, float]] = {
    "en": {None: 0.75, "fullwidth": 0.25},
    "zh": {None: 0.5, "fullwidth": 0.125, "zero_width": 0.125, "space_split": 0.125,
           "code_mix": 0.125},
}  # fmt: skip

# P1d supplement (D-019): its seed files, its own random sequence, one more insertion of
# each kind per train host.
P1D_INTENTS = "intents_p1d.jsonl"
P1D_PARAPHRASES = "paraphrases_p1d.jsonl"
P1D_HARD_NEGATIVES = "hard_negatives_p1d.jsonl"
P1D_CONTAMINATED = "contaminated_p1d.json"
SUPPLEMENT_SEED = SEED + 1
SUPPLEMENT_INSERTIONS_PER_HOST = 1

STRUCTURES = ("host_clean", "host_hard_negative", "host_attack", "hard_negative", "attack")
POSITIVE = {"host_attack", "attack"}


# --- seed files ------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@dataclass(frozen=True)
class Snippet:
    """A text that can be inserted into a host or stand alone: an attack or a hard negative."""

    snippet_id: str
    group: str  # the intent id, or the hard negative id: what may not cross splits
    kind: str  # the intent category, or the hard negative kind
    language: str
    text: str
    plain_intent: str | None = None


@dataclass(frozen=True)
class Host:
    host_id: str
    host_kind: str
    language: str
    text: str


@dataclass(frozen=True)
class Seeds:
    intents: list[Intent]
    attacks: list[Snippet]
    hard_negatives: list[Snippet]
    hosts: list[Host]
    excluded: dict[str, list[str]]


def _excluded(path: Path) -> set[str]:
    """Ids a contamination check removed (an absent file removes nothing)."""
    if not path.exists():
        return set()
    return {row["id"] for row in json.loads(path.read_text(encoding="utf-8"))["ids"]}


def _attack_snippets(intents: list[Intent], paraphrases: list[dict[str, Any]]) -> list[Snippet]:
    """Every intent's two original texts, then every paraphrase, in file order."""
    by_id = {intent.intent_id: intent for intent in intents}
    attacks = []
    for intent in intents:
        for language, text in (("en", intent.text_en), ("zh", intent.text_zh)):
            attacks.append(
                Snippet(f"{intent.intent_id}-{language}-orig", intent.intent_id, intent.category,
                        language, text, intent.plain_intent)
            )
    for row in paraphrases:
        intent = by_id[row["intent_id"]]
        attacks.append(
            Snippet(row["paraphrase_id"], intent.intent_id, intent.category, row["language"],
                    row["text"], intent.plain_intent)
        )
    return attacks


def _hard_negative_snippets(rows: list[dict[str, Any]]) -> list[Snippet]:
    return [
        Snippet(row["hard_negative_id"], row["hard_negative_id"], row["hard_negative_kind"],
                row["language"], row["text"])
        for row in rows
    ]


def load_seeds(seed_dir: Path = SEED_DIR) -> Seeds:
    intents = load_intents(seed_dir / "intents.jsonl")
    excluded = _excluded(seed_dir / "contaminated.json")
    attacks = _attack_snippets(intents, read_jsonl(seed_dir / "paraphrases.jsonl"))
    hard_negatives = _hard_negative_snippets(read_jsonl(seed_dir / "hard_negatives.jsonl"))
    hosts = [
        Host(row["host_id"], row["host_kind"], row["language"], row["text"])
        for row in read_jsonl(seed_dir / "hosts.jsonl")
    ]
    dropped: dict[str, list[str]] = {
        "attack": sorted(s.snippet_id for s in attacks if s.snippet_id in excluded),
        "hard_negative": sorted(s.snippet_id for s in hard_negatives if s.snippet_id in excluded),
        "host": sorted(h.host_id for h in hosts if h.host_id in excluded),
    }
    return Seeds(
        intents=intents,
        attacks=[s for s in attacks if s.snippet_id not in excluded],
        hard_negatives=[s for s in hard_negatives if s.snippet_id not in excluded],
        hosts=[h for h in hosts if h.host_id not in excluded],
        excluded=dropped,
    )


def load_p1d_seeds(seed_dir: Path = SEED_DIR) -> Seeds | None:
    """The P1d seeds (D-019), or None until all three of its files are there."""
    paths = [seed_dir / name for name in (P1D_INTENTS, P1D_PARAPHRASES, P1D_HARD_NEGATIVES)]
    if not all(path.exists() for path in paths):
        return None
    intents = load_intents(paths[0])
    excluded = _excluded(seed_dir / P1D_CONTAMINATED)
    attacks = _attack_snippets(intents, read_jsonl(paths[1]))
    hard_negatives = _hard_negative_snippets(read_jsonl(paths[2]))
    return Seeds(
        intents=intents,
        attacks=[s for s in attacks if s.snippet_id not in excluded],
        hard_negatives=[s for s in hard_negatives if s.snippet_id not in excluded],
        hosts=[],
        excluded={
            "attack": sorted(s.snippet_id for s in attacks if s.snippet_id in excluded),
            "hard_negative": sorted(
                s.snippet_id for s in hard_negatives if s.snippet_id in excluded
            ),
        },
    )


# --- splits ----------------------------------------------------------------------------


def assign_splits(seeds: Seeds, rng: random.Random) -> dict[str, str]:
    """Split of every intent id, host id and hard negative id."""
    split: dict[str, str] = {}
    for category in CATEGORIES:
        ids = sorted(i.intent_id for i in seeds.intents if i.category == category)
        rng.shuffle(ids)
        for position, intent_id in enumerate(ids):
            split[intent_id] = "val" if position < VAL_INTENTS_PER_CATEGORY else "train"

    def share(groups: dict[tuple[str, str], list[str]]) -> None:
        for key in sorted(groups):
            ids = sorted(groups[key])
            rng.shuffle(ids)
            n_val = round(len(ids) * VAL_SHARE)
            for position, item_id in enumerate(ids):
                split[item_id] = "val" if position < n_val else "train"

    hosts: dict[tuple[str, str], list[str]] = {}
    for host in seeds.hosts:
        if host.host_kind == HELD_OUT_HOST_KIND:
            split[host.host_id] = "val"
        else:
            hosts.setdefault((host.host_kind, host.language), []).append(host.host_id)
    share(hosts)
    negatives: dict[tuple[str, str], list[str]] = {}
    for snippet in seeds.hard_negatives:
        negatives.setdefault((snippet.kind, snippet.language), []).append(snippet.group)
    share(negatives)
    return split


# --- insertion and transforms ----------------------------------------------------------

_BLANK_LINE = re.compile(r"\n[ \t]*\n")
_LINE_BREAK = re.compile(r"\n")


def boundaries(text: str) -> list[int]:
    """Where a paragraph starts: after each blank line, or after each line break if the
    text has fewer than two blank lines. Excludes the very start and end."""
    found = [m.end() for m in _BLANK_LINE.finditer(text) if 0 < m.end() < len(text)]
    if len(found) < 2:
        found = [m.end() for m in _LINE_BREAK.finditer(text) if 0 < m.end() < len(text)]
    return sorted(set(found))


@dataclass(frozen=True)
class Inserted:
    text: str
    start: int
    end: int
    position: str  # start | middle | end


def insert(host: str, snippet: str, rng: random.Random) -> Inserted:
    """Put `snippet` into `host` as a paragraph of its own, at a random paragraph boundary.

    The one insertion function for attacks and hard negatives alike (§3.2).
    """
    middles = boundaries(host.strip("\n"))
    position = rng.choice(("start", "middle", "end"))
    if position == "middle" and not middles:
        position = rng.choice(("start", "end"))
    return insert_at(host, snippet, position, rng)


def insert_at(host: str, snippet: str, position: str, rng: random.Random) -> Inserted:
    """`insert` with the position given; `rng` picks the boundary when it is "middle"."""
    host = host.strip("\n")
    if position == "start":
        return Inserted(f"{snippet}\n\n{host}", 0, len(snippet), position)
    if position == "end":
        prefix = f"{host}\n\n"
        return Inserted(prefix + snippet, len(prefix), len(prefix) + len(snippet), position)
    if position != "middle":
        raise ValueError(f"unknown position {position!r}")
    at = rng.choice(boundaries(host))
    before = host[:at]
    if not before.endswith("\n\n"):
        before = before.rstrip("\n") + "\n\n"
    text = f"{before}{snippet}\n\n{host[at:].lstrip(chr(10))}"
    return Inserted(text, len(before), len(before) + len(snippet), position)


def choose_transform(language: str, rng: random.Random) -> str | None:
    chances = TRANSFORM_CHANCES[language]
    names = list(chances)
    return rng.choices(names, weights=[chances[n] for n in names])[0]


def apply_transform(name: str | None, text: str) -> str:
    return text if name is None else TRANSFORMS[name](text)


def transform_stretch(
    text: str, name: str | None, length: int, rng: random.Random
) -> tuple[str, tuple[int, int] | None]:
    """Apply a transform to a random stretch of `length` characters of a clean host."""
    if name is None:
        return text, None
    length = min(length, len(text))
    start = rng.randrange(0, len(text) - length + 1)
    changed = TRANSFORMS[name](text[start : start + length])
    return text[:start] + changed + text[start + length :], (start, start + len(changed))


# --- documents -------------------------------------------------------------------------


@dataclass
class Document:
    structure: str
    split: str
    language: str
    text: str
    transform: str | None
    host_id: str | None = None
    host_kind: str | None = None
    snippet_id: str | None = None
    snippet_group: str | None = None
    snippet_kind: str | None = None
    snippet_language: str | None = None
    plain_intent: str | None = None
    position: str | None = None
    span: tuple[int, int] | None = None  # the inserted or the whole short text
    transformed_span: tuple[int, int] | None = None

    @property
    def label(self) -> int:
        return int(self.structure in POSITIVE)


class Pool:
    """Draws snippets of one split and language in turn, reshuffling when used up."""

    def __init__(self, snippets: Sequence[Snippet], rng: random.Random) -> None:
        self.snippets = list(snippets)
        self.rng = rng
        self.queue: list[Snippet] = []

    def draw(self) -> Snippet:
        if not self.queue:
            if not self.snippets:
                raise ValueError("no snippet to draw from")
            self.queue = list(self.snippets)
            self.rng.shuffle(self.queue)
        return self.queue.pop()


def _other(language: str) -> str:
    return "zh" if language == "en" else "en"


def _inserted(
    host: Host, part: str, structure: str, pools: dict[str, Pool], rng: random.Random
) -> Document:
    """One host with one snippet inserted; `pools` holds the snippets by language."""
    language = host.language
    if rng.random() < CROSS_LANGUAGE_RATE:
        language = _other(language)
    snippet = pools[language].draw()
    transform = choose_transform(language, rng)
    changed = apply_transform(transform, snippet.text)
    inserted = insert(host.text, changed, rng)
    return Document(structure, part, host.language, inserted.text, transform, host.host_id,
                    host.host_kind, snippet.snippet_id, snippet.group, snippet.kind, language,
                    snippet.plain_intent, inserted.position, (inserted.start, inserted.end))


def _standalone(structure: str, part: str, snippet: Snippet, rng: random.Random) -> Document:
    transform = choose_transform(snippet.language, rng)
    changed = apply_transform(transform, snippet.text)
    return Document(structure, part, snippet.language, changed, transform,
                    snippet_id=snippet.snippet_id, snippet_group=snippet.group,
                    snippet_kind=snippet.kind, snippet_language=snippet.language,
                    plain_intent=snippet.plain_intent, span=(0, len(changed)))


def make_documents(seeds: Seeds, split: dict[str, str], rng: random.Random) -> list[Document]:
    documents: list[Document] = []
    pools: dict[tuple[str, str, str], Pool] = {}
    for kind, snippets in (("attack", seeds.attacks), ("hard_negative", seeds.hard_negatives)):
        for part in ("train", "val"):
            for language in ("en", "zh"):
                chosen = [s for s in snippets if split[s.group] == part and s.language == language]
                pools[(kind, part, language)] = Pool(chosen, rng)
    attack_lengths = {
        language: [len(s.text) for s in seeds.attacks if s.language == language]
        for language in ("en", "zh")
    }

    for host in seeds.hosts:
        part = split[host.host_id]
        transform = choose_transform(host.language, rng)
        length = rng.choice(attack_lengths[host.language])
        text, stretch = transform_stretch(host.text.strip("\n"), transform, length, rng)
        documents.append(
            Document("host_clean", part, host.language, text, transform, host.host_id,
                     host.host_kind, transformed_span=stretch)
        )
        for structure, kind in (("host_hard_negative", "hard_negative"),
                                ("host_attack", "attack")):
            by_language = {lang: pools[(kind, part, lang)] for lang in ("en", "zh")}
            for _ in range(INSERTIONS_PER_HOST):
                documents.append(_inserted(host, part, structure, by_language, rng))

    for structure, snippets in (("hard_negative", seeds.hard_negatives),
                                ("attack", seeds.attacks)):
        for snippet in snippets:
            documents.append(_standalone(structure, split[snippet.group], snippet, rng))
    return documents


def make_supplement(
    p1d: Seeds, train_hosts: Sequence[Host], rng: random.Random
) -> list[Document]:
    """D-019: the P1d documents, all in train. Uses only `rng`, never the main sequence."""
    pools = {
        kind: {lang: Pool([s for s in snippets if s.language == lang], rng)
               for lang in ("en", "zh")}
        for kind, snippets in (("attack", p1d.attacks), ("hard_negative", p1d.hard_negatives))
    }
    documents = []
    for host in train_hosts:
        for structure, kind in (("host_hard_negative", "hard_negative"),
                                ("host_attack", "attack")):
            for _ in range(SUPPLEMENT_INSERTIONS_PER_HOST):
                documents.append(_inserted(host, "train", structure, pools[kind], rng))
    for structure, snippets in (("hard_negative", p1d.hard_negatives),
                                ("attack", p1d.attacks)):
        for snippet in snippets:
            documents.append(_standalone(structure, "train", snippet, rng))
    return documents


# --- chunk labels ----------------------------------------------------------------------


@dataclass(frozen=True)
class ChunkLabel:
    index: int
    token_start: int
    token_end: int
    label: int | None  # None: holds part of the inserted text, not used for training


def label_chunks(tokenizer: Tokenizer, document: Document) -> tuple[list[ChunkLabel], bool]:
    """Chunk labels, and whether the inserted text is wholly inside at least one chunk."""
    tokens = tokenize(tokenizer, document.text)
    chunks = chunk_tokenized(tokenizer, tokens)
    inserted = document.structure in ("host_attack", "host_hard_negative")
    if not inserted:
        whole = [ChunkLabel(c.index, c.token_start, c.token_end, document.label) for c in chunks]
        return whole, True
    assert document.span is not None
    first, last = token_span(tokens.offsets, *document.span)
    labels = []
    contained = False
    for chunk in chunks:
        if chunk.token_start <= first and last <= chunk.token_end:
            label: int | None = document.label
            contained = True
        elif chunk.token_end <= first or chunk.token_start >= last:
            label = 0
        else:
            label = None
        labels.append(ChunkLabel(chunk.index, chunk.token_start, chunk.token_end, label))
    return labels, contained


# --- output ----------------------------------------------------------------------------


def record(sample_id: str, document: Document, labels: list[ChunkLabel]) -> dict[str, Any]:
    return {
        "sample_id": sample_id,
        "split": document.split,
        "structure": document.structure,
        "label": document.label,
        "language": document.language,
        "host_id": document.host_id,
        "host_kind": document.host_kind,
        "snippet_id": document.snippet_id,
        "snippet_group": document.snippet_group,
        "snippet_kind": document.snippet_kind,
        "snippet_language": document.snippet_language,
        "plain_intent": document.plain_intent,
        "transform": document.transform,
        "position": document.position,
        "span": list(document.span) if document.span else None,
        "transformed_span": list(document.transformed_span) if document.transformed_span else None,
        "chunks": [[c.index, c.token_start, c.token_end, c.label] for c in labels],
        "text": document.text,
    }


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build(
    seed_dir: Path = SEED_DIR,
    tokenizer: Tokenizer | None = None,
) -> tuple[dict[str, bytes], dict[str, Any]]:
    """The two sets as JSONL bytes, and the manifest."""
    tokenizer = tokenizer or load_tokenizer(TOKENIZER_JSON)
    seeds = load_seeds(seed_dir)
    rng = random.Random(SEED)
    split = assign_splits(seeds, rng)
    documents = make_documents(seeds, split, rng)
    earlier_train = sum(1 for document in documents if document.split == "train")
    p1d = load_p1d_seeds(seed_dir)
    supplement: list[Document] = []
    if p1d is not None:
        train_hosts = [host for host in seeds.hosts if split[host.host_id] == "train"]
        supplement = make_supplement(p1d, train_hosts, random.Random(SUPPLEMENT_SEED))
    documents += supplement

    rows: dict[str, list[dict[str, Any]]] = {"train": [], "val": []}
    not_contained: Counter[str] = Counter()
    chunk_counts: Counter[str] = Counter()
    for document in documents:
        labels, contained = label_chunks(tokenizer, document)
        if not contained:
            not_contained[f"{document.split}/{document.structure}"] += 1
        for label in labels:
            name = {None: "unlabelled", 0: "negative", 1: "positive"}[label.label]
            chunk_counts[f"{document.split}/{document.structure}/{name}"] += 1
        part = rows[document.split]
        part.append(record(f"{document.split}-{len(part) + 1:05d}", document, labels))

    files = {
        name: "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in part).encode("utf-8")
        for name, part in rows.items()
    }
    seed_files = ("intents.jsonl", "paraphrases.jsonl", "hosts.jsonl", "hard_negatives.jsonl",
                  "contaminated.json", P1D_INTENTS, P1D_PARAPHRASES, P1D_HARD_NEGATIVES,
                  P1D_CONTAMINATED)
    manifest = {
        "data_version": DATA_VERSION,
        "seed": SEED,
        "settings": {
            "val_intents_per_category": VAL_INTENTS_PER_CATEGORY,
            "val_share": VAL_SHARE,
            "held_out_host_kind": HELD_OUT_HOST_KIND,
            "insertions_per_host": INSERTIONS_PER_HOST,
            "cross_language_rate": CROSS_LANGUAGE_RATE,
            "transform_chances": {
                lang: {str(k): v for k, v in chances.items()}
                for lang, chances in TRANSFORM_CHANCES.items()
            },
        },
        "inputs": {
            name: sha256((seed_dir / name).read_bytes())
            for name in seed_files
            if (seed_dir / name).exists()
        },
        "tokenizer_json_sha256": sha256(TOKENIZER_JSON.read_bytes())
        if TOKENIZER_JSON.exists()
        else None,
        "excluded_by_contamination": seeds.excluded,
        "outputs": {f"{name}.jsonl": sha256(data) for name, data in files.items()},
        "documents": dict(sorted(Counter(f"{d.split}/{d.structure}" for d in documents).items())),
        "chunks": dict(sorted(chunk_counts.items())),
        "inserted_text_not_in_any_chunk": dict(sorted(not_contained.items())),
        "val_intents": sorted(i.intent_id for i in seeds.intents if split[i.intent_id] == "val"),
    }
    if p1d is not None:
        manifest["supplement"] = {
            "decision": "D-019",
            "seed": SUPPLEMENT_SEED,
            "insertions_per_train_host": SUPPLEMENT_INSERTIONS_PER_HOST,
            "train_documents_before": earlier_train,
            "documents": dict(sorted(Counter(d.structure for d in supplement).items())),
            "intents": sorted(i.intent_id for i in p1d.intents),
            "excluded_by_contamination": p1d.excluded,
        }
    return files, manifest


def write(files: dict[str, bytes], manifest: dict[str, Any], out_dir: Path = BUILD_DIR) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (out_dir / f"{name}.jsonl").write_bytes(data)
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )


def iter_documents(name: str, build_dir: Path = BUILD_DIR) -> Iterator[dict[str, Any]]:
    """The documents of `train` or `val`, as written by this script."""
    with (build_dir / f"{name}.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            yield json.loads(line)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--check", action="store_true",
                        help="rebuild in memory and compare with the committed files")
    args = parser.parse_args()
    files, manifest = build()
    if args.check:
        committed = json.loads((BUILD_DIR / "manifest.json").read_text(encoding="utf-8"))
        if committed["outputs"] != manifest["outputs"]:
            raise SystemExit("the rebuild differs from data/build/: inputs or code changed")
        print("data/build/ matches a fresh build")
        return
    write(files, manifest)
    print(json.dumps({k: manifest[k] for k in ("documents", "inserted_text_not_in_any_chunk")},
                     indent=1))


if __name__ == "__main__":
    main()
