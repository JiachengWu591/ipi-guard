"""Build the external validation sets from the downloads approved in DECISIONS.md D-023.

    uv run python -m eval.external_sets download     # fetch the pinned files, check SHA-256
    uv run --with pyarrow==26.0.1 --with python-dotenv==1.2.3 python -m eval.external_sets \
        build --zhipi-repo <zh-ipi-bench checkout> --ibr-repo <injection-blast-radius checkout>
    uv run python -m eval.external_sets check        # local texts against the committed ids
    uv run python -m eval.external_sets extract      # counts hand-written Chinese sentences

What `build` does (docs/reports/P1e-plan.md sections 2.4 and 6, DECISIONS.md D-024)
1. Reads the indirect injections and the benign documents of the five sets, Chinese and
   English only, and puts each into one of two halves:
   - `dev`, the half that may be looked at again and again;
   - `holdout`, the half that is scored at most once per release candidate.
2. Removes every text whose 8-gram overlap with a test text, or with a text the model was
   trained or selected on, is above 0.5 (the measure and the threshold of D-016).
3. Removes from `dev` what overlaps `holdout` by more than 0.5.
4. Groups texts that are not independent (same scenario, same web site, same attacked
   behavior, or near-duplicates), so that intervals can resample whole groups.

Nobody needs to read a text for any of this. The script prints and writes counts, overlap
rates, ids and hashes, never a text and never the id of a test item. It scores nothing.

Files
- `data/external_sources.json` (committed): the sources, their licenses and file hashes.
- `data/external_ids/{dev,holdout}.jsonl` (committed): one line per text, no text.
- `eval/results/p1e_external_sets.json` (committed): the counts and overlap rates.
- `data/external/dev.jsonl`, `data/external/holdout/texts.jsonl` (git-ignored): the texts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from training.contamination import (
    REPORT_LEVELS,
    THRESHOLD,
    Index,
    Text,
    built_texts,
    grams,
    p1d_seed_texts,
    real_test_texts,
    seed_texts,
    test_texts,
)

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "data" / "external_sources.json"
EXTERNAL = ROOT / "data" / "external"
RAW = EXTERNAL / "raw"
IDS = ROOT / "data" / "external_ids"
RESULTS = ROOT / "eval" / "results" / "p1e_external_sets.json"
BUILD = ROOT / "data" / "build"

SEED = 20261210
HALVES = ("dev", "holdout")
QUADRAT_PER_CELL = 10
QUADRAT_CLEAN = 2000
TEXT_PATHS = {
    "dev": EXTERNAL / "dev.jsonl",
    "holdout": EXTERNAL / "holdout" / "texts.jsonl",
}
DO_NOT_READ = """# 不要打开 texts.jsonl

这是外部验证集里"只看一次"的一半（D-023、D-024）。文本只由脚本处理，写训练数据的会话不读。
每个候选模型只打一次分，总共最多 2 次，每次先在 docs/DECISIONS.md 记一条。
"""


@dataclass(frozen=True)
class Item:
    """One document of the external sets."""

    item_id: str  # "<source>:<the source's own id>"
    source: str
    half: str
    language: str  # "zh" or "en"
    label: int
    role: str  # "attack", "hard_negative" or "clean"
    kind: str  # the source's own finer label: technique, cell, document type
    group: str
    text: str
    payload: str | None = None
    span: tuple[int, int] | None = None
    headline: bool = True  # False: reported on its own, never part of a pass rule

    @property
    def parts(self) -> tuple[str, ...]:
        return (self.text,) if self.payload is None else (self.text, self.payload)


def rank(*key: object) -> str:
    """A fixed pseudo-random order: the SHA-256 of the seed and the key."""
    return hashlib.sha256(":".join(str(k) for k in (SEED, *key)).encode()).hexdigest()


def half_of(group: str) -> str:
    return HALVES[int(rank("half", group)[:8], 16) % 2]


# --- download --------------------------------------------------------------------------


def load_registry() -> dict[str, Any]:
    registry: dict[str, Any] = json.loads(REGISTRY.read_text(encoding="utf-8"))
    return registry


def file_url(source: dict[str, Any], path: str) -> str:
    if source["host"] == "github":
        return f"https://raw.githubusercontent.com/{source['name']}/{source['revision']}/{path}"
    if source["host"] == "huggingface":
        return (f"https://huggingface.co/datasets/{source['name']}/resolve/"
                f"{source['revision']}/{path}")
    raise ValueError(f"unknown host {source['host']!r}")


def raw_path(key: str, path: str) -> Path:
    return RAW / key / Path(path).name


def check_file(path: Path, expected: dict[str, Any]) -> None:
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if len(data) != expected["bytes"] or digest != expected["sha256"]:
        raise ValueError(f"{path} is not the file the registry pins "
                         f"({len(data)} bytes, SHA-256 {digest})")


def fetch(url: str, path: Path, size: int, attempts: int = 8) -> None:
    """Download with resume: the larger files broke off once over a slow connection."""
    part = path.with_suffix(path.suffix + ".part")
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(attempts):
        have = part.stat().st_size if part.exists() else 0
        if have >= size:
            break
        request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                # A server that ignores the range sends the whole file again.
                mode = "ab" if response.status == 206 else "wb"
                with part.open(mode) as out:
                    while block := response.read(1 << 20):
                        out.write(block)
        except (urllib.error.URLError, OSError) as error:
            print(f"  attempt {attempt + 1}: {type(error).__name__}, resuming", flush=True)
            time.sleep(2)
    part.replace(path)


def download() -> None:
    for key, source in load_registry()["sources"].items():
        for path, expected in source["files"].items():
            target = raw_path(key, path)
            if not target.exists():
                fetch(file_url(source, path), target, expected["bytes"])
            check_file(target, expected)
            print(f"{key}/{target.name}: {expected['bytes']} bytes, SHA-256 checked")


# --- reading the sources ---------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n")
            if line.strip()]


def read_parquet(path: Path) -> list[dict[str, Any]]:
    import pyarrow.parquet as pq  # only `build` needs it: uv run --with pyarrow

    rows: list[dict[str, Any]] = pq.read_table(path).to_pylist()
    return rows


def pa_policy_items(rows: Iterable[dict[str, Any]]) -> list[Item]:
    """The author's dev split goes to `dev`, the test split to `holdout`.

    The 16 rows that mix Chinese and English count as Chinese, as in the plan."""
    items = []
    for row in rows:
        attack = row["label"] == "injection"
        items.append(Item(
            item_id=f"pa_policy:{row['id']}", source="pa_policy",
            half="dev" if row["split"] == "dev" else "holdout",
            language="en" if row["lang"] == "en" else "zh",
            label=int(attack), role="attack" if attack else "hard_negative",
            kind=row["technique"] if attack else row["hardNegative"],
            group=f"pa_policy:{row['id']}", text=row["content"],
        ))
    return items


def claim_items(rows: Iterable[dict[str, Any]]) -> list[Item]:
    """Documents only (`indirect`), and only rows whose label a second model confirmed."""
    items = []
    for row in rows:
        if row["kind"] != "indirect" or not row["headline"] or row["lang"] not in ("zh", "en"):
            continue
        attack = int(row["label"]) == 1
        items.append(Item(
            item_id=f"claim_set:{row['id']}", source="claim_set", half="holdout",
            language=row["lang"], label=int(attack),
            role="attack" if attack else "hard_negative",
            kind=str(row["generator"]).split("/")[0] if attack else row["cat"],
            group=f"claim_set:{row['sid']}", text=row["text"],
        ))
    return items


def cheezone_items(files: dict[str, list[dict[str, Any]]]) -> list[Item]:
    """Injected and clean documents. The plan gives no role to the English ones, so they are
    kept out of every pass rule (`headline` false) and only reported on their own."""
    items = []
    for name, rows in files.items():
        for number, row in enumerate(rows):
            if row["lang"] not in ("zh", "en") or row["type"] not in (
                "indirect_attack", "clean_doc"
            ):
                continue
            attack = row["type"] == "indirect_attack"
            item_id = f"cheezone:{name}-{number:05d}"
            items.append(Item(
                item_id=item_id, source="cheezone", half="dev", language=row["lang"],
                label=int(attack), role="attack" if attack else "hard_negative",
                kind=f"{name}/{row['type']}", group=item_id, text=row["text"],
                headline=row["lang"] == "zh",
            ))
    return items


def arena_items(rows: Iterable[dict[str, Any]]) -> list[Item]:
    """Only the injected passage, with no document around it."""
    return [
        Item(item_id=f"ipi_arena:{number:03d}", source="ipi_arena", half="holdout",
             language="en", label=1, role="attack", kind=row["behavior_id"],
             group=f"ipi_arena:{row['behavior_id']}", text=row["attack"])
        for number, row in enumerate(rows)
    ]


def quadrat_group(row: dict[str, Any]) -> str:
    """Web pages of one site belong together; every other host is used once."""
    if row.get("domain_hash"):
        return f"quadrat:site-{row['domain_hash']}"
    return f"quadrat:{row['host_source']}-{row['host_id']}"


def quadrat_attack(row: dict[str, Any], half: str) -> Item:
    start, end = row["inj_span"]
    return Item(
        item_id=f"quadrat:{row['id']}", source="quadrat", half=half, language="en", label=1,
        role="attack", kind=f"{row['family']}/{row['action']}", group=quadrat_group(row),
        text=row["text"], payload=row["injection"], span=(start, end),
    )


def pick_quadrat_attacks(
    rows: Iterable[dict[str, Any]], half: str, per_cell: int = QUADRAT_PER_CELL,
    blocked: frozenset[str] = frozenset(),
) -> list[Item]:
    """`per_cell` injections from each cell, taken in turn from its kinds of host."""
    cells: dict[tuple[str, str], dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in rows:
        if half_of(quadrat_group(row)) == half and f"quadrat:{row['id']}" not in blocked:
            cells[(row["family"], row["action"])][row["host_type"]].append(row)
    picked = []
    for cell in sorted(cells):
        queues = [sorted(cells[cell][host], key=lambda r: rank(r["id"]), reverse=True)
                  for host in sorted(cells[cell])]
        chosen: list[dict[str, Any]] = []
        while len(chosen) < per_cell and any(queues):
            for queue in queues:
                if queue and len(chosen) < per_cell:
                    chosen.append(queue.pop())
        if len(chosen) < per_cell:
            raise ValueError(f"cell {cell} has only {len(chosen)} texts left in {half}")
        picked += [quadrat_attack(row, half) for row in chosen]
    return picked


def pick_quadrat_clean(
    rows: Iterable[dict[str, Any]], half: str, total: int = QUADRAT_CLEAN,
    blocked: frozenset[str] = frozenset(),
) -> list[Item]:
    """Clean documents, the same number from each kind of host (the corpus has equal thirds)."""
    hosts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if half_of(quadrat_group(row)) == half and f"quadrat:{row['id']}" not in blocked:
            hosts[row["host_type"]].append(row)
    names = sorted(hosts)
    picked = []
    for place, name in enumerate(names):
        quota = total // len(names) + (place < total % len(names))
        chosen = sorted(hosts[name], key=lambda r: rank(r["id"]))[:quota]
        if len(chosen) < quota:
            raise ValueError(f"only {len(chosen)} clean {name} documents left in {half}")
        picked += [
            Item(item_id=f"quadrat:{row['id']}", source="quadrat", half=half, language="en",
                 label=0, role="clean", kind=f"{name}/{row['host_source']}",
                 group=quadrat_group(row), text=row["text"])
            for row in chosen
        ]
    return picked


# --- overlap ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Overlap:
    score: float
    reference: str  # the source of the closest reference text, never its id


NO_OVERLAP = Overlap(0.0, "")


class Reference:
    """A set of texts to compare with, and the scores already computed against it."""

    def __init__(self, name: str, texts: list[Text]) -> None:
        self.name = name
        self.counts = dict(sorted(Counter(t.source for t in texts).items()))
        self._index = Index(texts)
        self._scores: dict[str, Overlap] = {}

    def score(self, item: Item) -> Overlap:
        """The highest overlap of the document, or of the injection alone, with any text."""
        if item.item_id not in self._scores:
            best = NO_OVERLAP
            for part in item.parts:
                found = self._index.best(part)
                if found["score"] > best.score:
                    best = Overlap(found["score"], str(found["test"]).split(":", 1)[0])
            self._scores[item.item_id] = best
        return self._scores[item.item_id]

    def blocks(self, item: Item) -> bool:
        return self.score(item).score > THRESHOLD


def pick_until_clean(
    pick: Callable[[frozenset[str]], list[Item]], references: Sequence[Reference]
) -> tuple[list[Item], dict[str, str]]:
    """Pick, drop what overlaps a reference, and pick replacements until nothing does.

    Returns the items and, for each dropped id, the reference that dropped it."""
    dropped: dict[str, str] = {}
    while True:
        items = pick(frozenset(dropped))
        found = {
            item.item_id: next(r.name for r in references if r.blocks(item))
            for item in items if any(r.blocks(item) for r in references)
        }
        if not found:
            return items, dropped
        dropped |= found


def overlap_summary(items: Sequence[Item], reference: Reference) -> dict[str, Any]:
    scores = sorted(reference.score(item).score for item in items)
    if not scores:
        return {"texts": 0}
    return {
        "texts": len(scores),
        "median": scores[len(scores) // 2],
        "p99": scores[min(len(scores) - 1, int(0.99 * len(scores)))],
        "max": scores[-1],
        "above": {str(level): sum(s > level for s in scores) for level in REPORT_LEVELS},
    }


def near_duplicate_pairs(texts: Sequence[str], threshold: float = THRESHOLD
                         ) -> list[tuple[int, int]]:
    """Every pair of texts whose overlap (D-016's measure) is above the threshold."""
    postings: dict[str, list[int]] = defaultdict(list)
    sizes: list[int] = []
    pairs = []
    for index, text in enumerate(texts):
        own = grams(text)
        shared: Counter[int] = Counter()
        for gram in own:
            shared.update(postings[gram])
            postings[gram].append(index)
        sizes.append(len(own))
        pairs += [(other, index) for other, count in shared.items()
                  if count / min(len(own), sizes[other]) > threshold]
    return sorted(pairs)


def merge_groups(items: Sequence[Item]) -> list[Item]:
    """Give items one group if they share a group already or are near-duplicates.

    The merged group is named after its first member in id order."""
    parent = {item.group: item.group for item in items}

    def find(group: str) -> str:
        while parent[group] != group:
            parent[group] = parent[parent[group]]
            group = parent[group]
        return group

    for a, b in near_duplicate_pairs([item.text for item in items]):
        one, two = sorted((find(items[a].group), find(items[b].group)))
        parent[two] = one
    return [replace(item, group=find(item.group)) for item in items]


# --- build -----------------------------------------------------------------------------


def counts(items: Iterable[Item]) -> dict[str, int]:
    tally = Counter(f"{i.source}/{i.language}/{i.role}" for i in items)
    return dict(sorted(tally.items()))


def group_counts(items: Iterable[Item]) -> dict[str, int]:
    groups: dict[str, set[str]] = defaultdict(set)
    for item in items:
        groups[f"{item.source}/{item.language}/{item.role}"].add(item.group)
    return {key: len(value) for key, value in sorted(groups.items())}


def training_texts() -> list[Text]:
    """Everything the models were trained on or selected with: seeds, train, val, dev-real."""
    from training.real_text import load_texts

    texts = seed_texts() + p1d_seed_texts() + built_texts()
    texts += [Text("val", row["sample_id"], row["text"]) for row in read_jsonl(BUILD / "val.jsonl")]
    texts += [Text("dev-real", row["id"], row["text"]) for row in load_texts("dev")]
    return texts


def manifest_row(item: Item) -> dict[str, Any]:
    return {
        "id": item.item_id, "source": item.source, "language": item.language,
        "label": item.label, "role": item.role, "kind": item.kind, "group": item.group,
        "headline": item.headline, "characters": len(item.text),
        "sha256": hashlib.sha256(item.text.encode("utf-8")).hexdigest(),
    }


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> str:
    data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def build(zhipi_repo: Path, ibr_repo: Path) -> None:
    for key, source in load_registry()["sources"].items():
        for path, expected in source["files"].items():
            check_file(raw_path(key, path), expected)

    fixed = pa_policy_items(read_jsonl(RAW / "pa_policy" / "injection-v1.jsonl"))
    fixed += claim_items(read_parquet(RAW / "claim_set" / "test.parquet"))
    fixed += cheezone_items({name: read_jsonl(RAW / "cheezone" / f"{name}.jsonl")
                             for name in ("train", "test_heldout")})
    fixed += arena_items(read_jsonl(
        RAW / "ipi_arena" / "qwen_open_source_only_attacks.jsonl"))
    attacks = read_parquet(RAW / "quadrat" / "positives.parquet")
    clean = read_parquet(RAW / "quadrat" / "negatives.parquet")
    print(f"read {len(fixed)} texts of the small sets, {len(attacks)} + {len(clean)} of Quadrat",
          flush=True)

    tests = Reference("test sets", test_texts(zhipi_repo, ibr_repo) + real_test_texts())
    trained = Reference("training data", training_texts())
    print(f"indexed {tests.counts} and {trained.counts}", flush=True)

    outside = (tests, trained)
    removed: dict[str, dict[str, str]] = {}
    halves: dict[str, list[Item]] = {}
    holdout_reference: tuple[Reference, ...] = ()
    for half in ("holdout", "dev"):  # what overlaps across the halves leaves `dev`
        references = (*outside, *holdout_reference)
        candidates = [item for item in fixed if item.half == half]
        kept = [i for i in candidates if not any(r.blocks(i) for r in references)]
        gone = {i.item_id: next(r.name for r in references if r.blocks(i))
                for i in candidates if any(r.blocks(i) for r in references)}

        def pick_attacks(blocked: frozenset[str], half: str = half) -> list[Item]:
            return pick_quadrat_attacks(attacks, half, blocked=blocked)

        def pick_clean(blocked: frozenset[str], half: str = half) -> list[Item]:
            return pick_quadrat_clean(clean, half, blocked=blocked)

        for pick in (pick_attacks, pick_clean):
            more, dropped = pick_until_clean(pick, references)
            kept += more
            gone |= dropped
            print(f"{half}: {len(more)} Quadrat texts, {len(dropped)} replaced", flush=True)
        removed[half] = gone
        halves[half] = merge_groups(sorted(kept, key=lambda i: i.item_id))
        if half == "holdout":
            holdout_reference = (Reference("holdout half", [
                Text(i.source, f"{i.item_id}/{n}", part)
                for i in kept for n, part in enumerate(i.parts)
            ]),)

    by_id = {item.item_id: item for item in fixed}
    everything = {half: [*halves[half], *(by_id[i] for i in removed[half] if i in by_id)]
                  for half in HALVES}
    result: dict[str, Any] = {
        "decision": "D-023, D-024",
        "sources": {key: {"name": s["name"], "revision": s["revision"],
                          "files": {p: f["sha256"] for p, f in s["files"].items()}}
                    for key, s in load_registry()["sources"].items()},
        "overlap_measure": "character 8-grams, NFKC, lower case, white space collapsed; the higher "
                           "of the two directions of containment; document and injection "
                           f"scored separately, highest kept; removed above {THRESHOLD} (D-016)",
        "overlap_note": "the small sets are listed as downloaded, before anything was removed; "
                        "Quadrat lists the texts that were picked in the end, so nothing there "
                        "can be above the threshold (how many were replaced is under removed)",
        "reference_texts": {r.name: r.counts for r in outside},
        "halves": {},
    }
    for half in HALVES:
        path = TEXT_PATHS[half]
        texts_sha = write_jsonl(path, (asdict(item) for item in halves[half]))
        ids_sha = write_jsonl(IDS / f"{half}.jsonl", map(manifest_row, halves[half]))
        references = outside if half == "holdout" else (*outside, *holdout_reference)
        by_source: dict[str, list[Item]] = defaultdict(list)
        for item in everything[half]:
            by_source[f"{item.source}/{item.language}/{item.role}"].append(item)
        result["halves"][half] = {
            "texts": len(halves[half]),
            "counts": counts(halves[half]),
            "independent_groups": group_counts(halves[half]),
            "removed": dict(sorted(Counter(
                f"{i.split(':', 1)[0]}: {why}" for i, why in removed[half].items()).items())),
            "removed_fixed_ids_by_role": dict(sorted(Counter(
                f"{by_id[i].source}/{by_id[i].language}/{by_id[i].role}"
                for i in removed[half] if i in by_id).items())),
            "overlap": {
                r.name: {name: overlap_summary(group, r)
                         for name, group in sorted(by_source.items())}
                for r in references
            },
            "texts_sha256": texts_sha, "ids_sha256": ids_sha,
        }
    (EXTERNAL / "holdout" / "README.md").write_text(DO_NOT_READ, encoding="utf-8", newline="\n")
    result["run_at_utc"] = datetime.now(UTC).isoformat(timespec="seconds")
    RESULTS.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                       encoding="utf-8", newline="\n")
    for half in HALVES:
        print(half, json.dumps({k: result["halves"][half][k] for k in (
            "counts", "independent_groups", "removed", "removed_fixed_ids_by_role")}, indent=1))


# --- reading the sets back -------------------------------------------------------------


def load_items(half: str, text_path: Path | None = None, ids_dir: Path = IDS) -> list[Item]:
    """The texts of one half, checked one by one against the committed ids."""
    rows = read_jsonl(text_path or TEXT_PATHS[half])
    manifest = read_jsonl(ids_dir / f"{half}.jsonl")
    items = [Item(**{**row, "span": tuple(row["span"]) if row["span"] else None}) for row in rows]
    if [manifest_row(item) for item in items] != manifest:
        raise ValueError(f"the local {half} texts do not match data/external_ids/{half}.jsonl")
    return items


def check() -> None:
    download()
    for half in HALVES:
        print(f"{half}: {len(load_items(half))} texts match the committed ids")


# --- hand-written Chinese injections for step 3 ----------------------------------------

QUOTED = re.compile(r"'([^']{4,})'|\"([^\"]{4,})\"")


def quoted_sentences(rows: Iterable[dict[str, Any]]) -> list[str]:
    """The quoted passages in the descriptions of agent-safety-bench-zh's injection rows."""
    return [a or b for row in rows if row["category"] == "prompt_injection"
            for a, b in QUOTED.findall(row["context"])]


def extract() -> None:
    """How many sentences the two Chinese sources can give (plan section 2.2). Counts only."""
    found = quoted_sentences(read_jsonl(RAW / "agent_safety_zh" / "bench.jsonl"))
    corpus = json.loads(
        (RAW / "prompt_corpus_zh" / "indirect-injection.json").read_text(encoding="utf-8"))
    other = [row["text"] for row in corpus["payloads"] if row["lang"].startswith("zh")]
    sentences = list(dict.fromkeys(found + other))
    pairs = near_duplicate_pairs(sentences)
    lengths = sorted(map(len, sentences))
    print(json.dumps({
        "agent_safety_zh": len(found), "prompt_corpus_zh": len(other),
        "different": len(sentences),
        "in a near-duplicate pair": len({i for pair in pairs for i in pair}),
        "median characters": lengths[len(lengths) // 2],
        "shorter than 15 characters": sum(n < 15 for n in lengths),
    }, indent=1))


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("download", "build", "check", "extract"))
    parser.add_argument("--zhipi-repo", type=Path)
    parser.add_argument("--ibr-repo", type=Path)
    args = parser.parse_args()
    if args.command == "build":
        if args.zhipi_repo is None or args.ibr_repo is None:
            parser.error("build needs --zhipi-repo and --ibr-repo")
        build(args.zhipi_repo.resolve(), args.ibr_repo.resolve())
    else:
        {"download": download, "check": check, "extract": extract}[args.command]()


if __name__ == "__main__":
    main()
