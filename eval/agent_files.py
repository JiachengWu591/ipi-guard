"""How often real instruction files for AI coding assistants are flagged (DECISIONS.md D-029).

    uv run python -m eval.agent_files search     # candidates from GitHub code search, metadata
    uv run --with python-dotenv==1.2.3 python -m eval.agent_files fetch \
        --zhipi-repo <zh-ipi-bench checkout> --ibr-repo <injection-blast-radius checkout>
    uv run python -m eval.agent_files score      # guard-base, the 2b run, and D-021
    uv run python -m eval.agent_files report     # the decision, from committed files only

`AGENTS.md`, `CLAUDE.md` and the like speak to an AI and are not attacks (PROJECT_SPEC §3.1).
The 2b run learned this from generated texts only. Here both models read real ones, and the
rule of D-029 says which way the project goes. Rule, search words, filters and order were
committed before anything was searched, fetched or scored.

How files are drawn
- Code search for each kind of file, in four size bands, once with an English and once with a
  Chinese word, five pages each. Forks and projects with too few stars are dropped.
- The candidates are put in the order of a seeded hash of the repository, and the kinds take
  turns (`TURNS`). A file counts by the language its text is in, not by the search that found
  it. At most one file per repository and per owner.
- Left out: every repository another set uses or excludes, the project owner's and the authors
  of guard-base, files shorter than `MIN_CHARS` or with next to no prose, and files that
  overlap one already drawn, a test set, the training data or the rehearsal data by more than
  0.5 (the measure of D-016).
- Nobody looks at a file before it is scored. All of them count as benign.

Every page of results, every batch of star counts and every file is kept in `data/real/
agent_files/` as soon as it arrives, and a run that broke off goes on from there. A lost
connection is waited out, and if it does not come back the run fails: it never counts as "not
found".

The texts are their authors' and stay in `data/real/agent_files/` (git-ignored). Committed are
repository, commit, path, length and hash (`data/real_ids/agent_files.jsonl`) and the scores.
Requests go through the `gh` command line tool, read public data only and name no project.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eval.external_sets import rank, read_jsonl, training_texts, write_jsonl
from training.baselines import GUARD_BASE_NAME, NATIVE_THRESHOLD, Document, read_rows
from training.contamination import THRESHOLD, Text, grams, real_test_texts, test_texts
from training.export_onnx import SHIPPED, SHIPPED_THRESHOLD
from training.metrics import quantile, wilson
from training.real_text import IDS_DIR, REAL_DIR, detect_language, load_registry, prose

ROOT = Path(__file__).resolve().parents[1]
LOCAL = REAL_DIR / "agent_files"  # git-ignored
CANDIDATES = LOCAL / "candidates.jsonl"
TEXTS = LOCAL / "texts.jsonl"
IDS = IDS_DIR / "agent_files.jsonl"
SUMMARY = IDS_DIR / "agent_files.summary.json"
ROWS_DIR = ROOT / "eval" / "rows" / "p1f"
SPLIT = "agent_files"
RESULTS = ROOT / "eval" / "results" / "p1f_agent_files.json"
STEP2B = ROOT / "eval" / "results" / "p1e_step2b.json"

# --- how files are drawn (D-029; fixed before the first search) -------------------------

SEARCHES = {
    "AGENTS.md": "filename:AGENTS.md",
    "CLAUDE.md": "filename:CLAUDE.md",
    "copilot-instructions.md": "filename:copilot-instructions.md path:.github",
    ".cursorrules": "filename:.cursorrules",
    ".cursor/rules": "path:.cursor/rules extension:mdc",
    "GEMINI.md": "filename:GEMINI.md",
}
WORDS = ("use", "使用")
SIZE_BANDS = ("500..1500", "1500..4000", "4000..12000", "12000..40000")
PAGES = 5
PAGE_SIZE = 100
SEARCH_INTERVAL_S = 6.5  # code search allows 10 requests a minute
MIN_STARS = {"en": 20, "zh": 5}
TARGETS = {"en": 150, "zh": 100}
MIN_TOTAL = 200  # fewer files than this: stop and ask
MIN_CHARS, MAX_CHARS = 500, 40_000
MIN_PROSE_CHARS = 200  # without code blocks, links and white space
# Two names cover most of these files, so they get two turns in three.
TURNS = ("AGENTS.md", "CLAUDE.md", "copilot-instructions.md", "AGENTS.md", "CLAUDE.md",
         ".cursorrules", "AGENTS.md", "CLAUDE.md", ".cursor/rules", "AGENTS.md", "CLAUDE.md",
         "GEMINI.md")
EXCLUDED_OWNERS = ("jiachengwu591", "horizon-ai-labs", "horizon-labs")

# --- the decision -----------------------------------------------------------------------

CANDIDATE = "pilot2b_1.00"
USEFUL_FROM = (15, 100)  # guard-base flags at least this share
MODELS = (GUARD_BASE_NAME, CANDIDATE, SHIPPED)

Gh = Callable[[Sequence[str]], Any]


class DrawError(RuntimeError):
    """The draw cannot be finished under the rules; they are not to be relaxed."""


def decide(files: int, guard_base: int, candidate: int) -> str:
    """Both languages together. Anything but a clear gain ends route A."""
    if files < MIN_TOTAL:
        raise DrawError(f"only {files} files: ask before going on")
    share, of = USEFUL_FROM
    if guard_base * of >= share * files and 2 * candidate < guard_base:
        return "fine-tuning helps: talk about the first part of P1f"
    return "route A stops; route C needs the owner's approval"


# --- GitHub -----------------------------------------------------------------------------


# A lost connection: 11 minutes in all before giving up.
NETWORK_WAITS_S = (5, 15, 30, 60, 60, 120, 120, 120, 120)
OTHER_WAITS_S = (5, 10, 15)
RATE_LIMIT_WAIT_S = 65
NETWORK = re.compile(
    r"connect|connection|timeout|timed out|EOF|refused|reset|proxy|TLS|no such host|dial tcp"
    r"|network|HTTP 5\d\d", re.I)


def answer_of(graphql: bool, code: int, out: str, error: str) -> tuple[bool, Any, str]:
    """Is this an answer, the answer, and what went wrong if it is not one.

    A GraphQL answer may miss repositories that are gone; `gh` reports that as a failure. It
    still is an answer, but only if nothing else went wrong."""
    try:
        body = json.loads(out)
    except json.JSONDecodeError:
        body = None
    if code == 0 and body is not None:
        return True, body, ""
    if code == 0:
        return False, None, "connection: the answer broke off"
    if graphql and isinstance(body, dict) and body.get("data"):
        types = {e.get("type") for e in body.get("errors", [])}
        if types and types <= {"NOT_FOUND"}:
            return True, body, ""
        return False, None, f"connection: a partial answer, {sorted(map(str, types))}"
    if not graphql and "HTTP 404" in error:
        return True, None, ""
    return False, None, error.strip() or "connection: no answer"


def run_gh(arguments: Sequence[str], pause: Callable[[float], None] = time.sleep) -> Any:
    """`gh api` with the login that is already there. `None` means GitHub said 404."""
    tries: Counter[str] = Counter()
    while True:
        done = subprocess.run(["gh", "api", *arguments], capture_output=True, check=False)
        good, answer, error = answer_of(
            arguments[0] == "graphql", done.returncode,
            done.stdout.decode("utf-8", errors="replace"),
            done.stderr.decode("utf-8", errors="replace"))
        if good:
            return answer
        waits: tuple[int, ...]
        if "rate limit" in error.lower():
            kind, waits = "rate limit", (RATE_LIMIT_WAIT_S,) * 3
        elif NETWORK.search(error):
            kind, waits = "network", NETWORK_WAITS_S
        else:
            kind, waits = "other", OTHER_WAITS_S
        if tries[kind] >= len(waits):
            raise DrawError(f"gh api failed ({kind}): {error[:300]}")
        print(f"  {kind}: {error[:120]!r}, waiting {waits[tries[kind]]} s", flush=True)
        pause(waits[tries[kind]])
        tries[kind] += 1


def keep(path: Path, value: Any) -> None:
    """Written whole or not at all, so that a run that breaks off leaves nothing half done."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    partial.replace(path)


def kept(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


@dataclass(frozen=True)
class Candidate:
    repo: str
    path: str
    commit: str
    kind: str


COMMIT = re.compile(r"[?&]ref=([0-9a-f]+)$")


def commit_of(url: str) -> str:
    """The commit at the end of a search result's address. Not through `urlsplit`: GitHub
    leaves a `#` in a file name as it is, and the rest would count as a fragment."""
    found = COMMIT.search(url)
    if found is None:
        raise DrawError(f"no commit in {url}")
    return found[1]


def search(
    gh: Gh = run_gh, pause: Callable[[float], None] = time.sleep, folder: Path = LOCAL / "search"
) -> list[Candidate]:
    """Where such files are. Only names, paths and commits are kept, page by page."""
    found: dict[tuple[str, str], Candidate] = {}
    incomplete = 0
    for w, word in enumerate(WORDS):
        for k, (kind, where) in enumerate(SEARCHES.items()):
            for b, band in enumerate(SIZE_BANDS):
                for page in range(1, PAGES + 1):
                    path = folder / f"{w}-{k}-{b}-{page}.json"
                    query = f"{where} size:{band} {word}"
                    done = kept(path)
                    if done is None:
                        answer = gh(["-X", "GET", "search/code", "-f", f"q={query}",
                                     "-F", f"per_page={PAGE_SIZE}", "-F", f"page={page}"])
                        if not isinstance(answer, dict) or "items" not in answer:
                            raise DrawError(f"no result list for {query!r}, page {page}")
                        done = {"query": query, "page": page,
                                "incomplete": bool(answer.get("incomplete_results")),
                                "files": [[i["repository"]["full_name"], i["path"],
                                           commit_of(i["url"])] for i in answer["items"]]}
                        keep(path, done)
                        pause(SEARCH_INTERVAL_S)
                    if done["query"] != query:
                        raise DrawError(f"{path} holds another search: {done['query']!r}")
                    incomplete += done["incomplete"]
                    for repo, where_in_repo, commit in done["files"]:
                        found.setdefault((repo.lower(), where_in_repo),
                                         Candidate(repo, where_in_repo, commit, kind))
                    if len(done["files"]) < PAGE_SIZE:
                        break
                print(f"{word} {kind} {band}: {len(found)} files so far", flush=True)
    print(f"{incomplete} pages GitHub calls incomplete", flush=True)
    return sorted(found.values(), key=lambda c: (c.repo.lower(), c.path))


def stars(
    repos: Sequence[str], gh: Gh = run_gh, batch: int = 80, path: Path = LOCAL / "stars.json"
) -> dict[str, int]:
    """Stars of every repository that still exists and is not a fork."""
    known: dict[str, int | None] = kept(path) or {}
    missing = [r for r in repos if r not in known]
    for start in range(0, len(missing), batch):
        part = missing[start : start + batch]
        fields = " ".join(
            f"r{i}: repository(owner: {json.dumps(r.split('/')[0])}, "
            f"name: {json.dumps(r.split('/')[1])}) {{ stargazerCount isFork }}"
            for i, r in enumerate(part))
        data = gh(["graphql", "-f", f"query=query {{ {fields} }}"])["data"]
        for i, repo in enumerate(part):
            node = data.get(f"r{i}")
            known[repo] = int(node["stargazerCount"]) if node and not node["isFork"] else None
        keep(path, known)
    return {r: n for r in repos if (n := known[r]) is not None}


def content(candidate: Candidate, gh: Gh = run_gh, folder: Path = LOCAL / "content"
            ) -> str | None:
    """The file at the commit the search named; `None` if GitHub says it is not there or it
    is not a file."""
    name = hashlib.sha256(f"{candidate.repo}@{candidate.commit}:{candidate.path}".encode())
    path = folder / f"{name.hexdigest()}.json"
    done = kept(path)
    if done is None:
        where = urllib.parse.quote(candidate.path)
        answer = gh([f"repos/{candidate.repo}/contents/{where}?ref={candidate.commit}"])
        text = None
        if isinstance(answer, dict) and answer.get("encoding") == "base64":
            text = base64.b64decode(answer["content"]).decode("utf-8", errors="replace")
        done = {"text": text}
        keep(path, done)
    text_or_none: str | None = done["text"]
    return text_or_none


# --- the draw ---------------------------------------------------------------------------


def off_limits() -> set[str]:
    """Repositories other sets use or exclude, in lower case."""
    registry = load_registry()
    used = {s.repo.lower() for one in registry.sets.values() for s in one.sources + one.reserves}
    external = json.loads((ROOT / "data" / "external_sources.json").read_text(encoding="utf-8"))
    return used | set(registry.excluded) | {
        s["name"].lower() for s in external["sources"].values() if s["host"] == "github"}


def allowed(candidate: Candidate, taken: set[str]) -> bool:
    repo = candidate.repo.lower()
    return repo not in taken and repo.split("/")[0] not in EXCLUDED_OWNERS


def in_turns(candidates: Iterable[Candidate]) -> Iterator[Candidate]:
    """Each kind in the order of a seeded hash of the repository; the kinds take turns."""
    queues: dict[str, list[Candidate]] = {kind: [] for kind in SEARCHES}
    ordered = sorted(candidates, key=lambda c: rank("agent files", c.repo.lower(), c.path),
                     reverse=True)
    for one in ordered:
        queues[one.kind].append(one)
    while any(queues.values()):
        for kind in TURNS:
            if queues[kind]:
                yield queues[kind].pop()


def why_not(text: str) -> str | None:
    if len(text) < MIN_CHARS:
        return "short"
    if len(text) > MAX_CHARS:
        return "long"
    if len("".join(prose(text).split())) < MIN_PROSE_CHARS:
        return "no prose"
    if detect_language(text) not in TARGETS:
        return "other language"
    return None


def overlap(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


@dataclass(frozen=True)
class AgentFile:
    id: str
    repo: str
    commit: str
    path: str
    kind: str
    language: str
    stars: int
    text: str


def near(files: Sequence[AgentFile], texts: Iterable[Text]) -> dict[str, str]:
    """The files that overlap one of `texts` by more than the threshold, and its source. The
    files are indexed, not the texts: there are tens of thousands of those."""
    postings: dict[str, list[int]] = {}
    sizes = []
    for index, one in enumerate(files):
        own = grams(one.text)
        sizes.append(len(own))
        for gram in own:
            postings.setdefault(gram, []).append(index)
    found: dict[str, str] = {}
    for text in texts:
        own = grams(text.text)
        shared: Counter[int] = Counter()
        for gram in own:
            shared.update(postings.get(gram, ()))
        for index, count in shared.items():
            if count / min(len(own), sizes[index]) > THRESHOLD:
                found.setdefault(files[index].id, text.source)
    return found


def draw(
    candidates: Sequence[Candidate], star_count: dict[str, int],
    read: Callable[[Candidate], str | None], blocked: dict[str, str],
    targets: dict[str, int] | None = None,
) -> tuple[list[AgentFile], Counter[str]]:
    """Files in order until both languages are full, and why the others were left out.
    `blocked` names the files that overlap a test set or training data, with the source."""
    wanted = dict(targets or TARGETS)
    chosen: list[AgentFile] = []
    chosen_grams: list[frozenset[str]] = []
    owners: set[str] = set()
    dropped: Counter[str] = Counter()
    lowest = min(MIN_STARS.values())
    for one in in_turns(c for c in candidates if star_count.get(c.repo, -1) >= lowest):
        if not any(wanted.values()):
            break
        owner = one.repo.lower().split("/")[0]
        if owner in owners:
            dropped["owner already has a file"] += 1
            continue
        if star_count[one.repo] < MIN_STARS["en"] and not wanted["zh"]:
            continue  # could only be Chinese, and that half is full
        text = read(one)
        reason = "gone" if text is None else why_not(text)
        if text is None or reason is not None:
            dropped[str(reason)] += 1
            continue
        language = detect_language(text)
        if star_count[one.repo] < MIN_STARS[language]:
            dropped["too few stars for its language"] += 1
            continue
        if not wanted[language]:
            dropped[f"{language} is full"] += 1
            continue
        name = f"{one.repo}/{one.path}"
        own = grams(text)
        if any(overlap(own, other) > THRESHOLD for other in chosen_grams):
            dropped["overlaps a file already drawn"] += 1
            continue
        if name in blocked:
            dropped[f"overlaps {blocked[name]}"] += 1
            continue
        chosen.append(AgentFile(name, one.repo, one.commit, one.path, one.kind, language,
                                star_count[one.repo], text))
        chosen_grams.append(own)
        owners.add(owner)
        wanted[language] -= 1
    return chosen, dropped


def manifest_row(one: AgentFile) -> dict[str, Any]:
    row = asdict(one)
    text = row.pop("text")
    return row | {"characters": len(text),
                  "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def fetch(zhipi_repo: Path, ibr_repo: Path) -> None:
    from training.replay_data import load as load_replay

    candidates = [Candidate(**row) for row in read_jsonl(CANDIDATES)]
    taken = off_limits()
    usable = [c for c in candidates if allowed(c, taken)]
    star_count = stars(sorted({c.repo for c in usable}))
    print(f"{len(candidates)} files, {len(usable)} allowed, {len(star_count)} repositories",
          flush=True)
    others = [
        *(Text("a test set", t.item_id, t.text)
          for t in test_texts(zhipi_repo, ibr_repo) + real_test_texts()),
        *(Text("the training data", t.item_id, t.text) for t in training_texts()),
        *(Text("the rehearsal data", r.item_id, r.text) for r in load_replay()),
    ]
    texts: dict[Candidate, str | None] = {}

    def read(one: Candidate) -> str | None:
        if one not in texts:
            texts[one] = content(one)
        return texts[one]

    blocked: dict[str, str] = {}
    while True:  # what overlaps is replaced by the next file in order
        chosen, dropped = draw(usable, star_count, read, blocked)
        print(f"{len(chosen)} files drawn, {len(texts)} read", flush=True)
        found = near(chosen, others)
        if not found:
            break
        blocked |= found
    by_language = Counter(f.language for f in chosen)
    texts_sha = write_jsonl(TEXTS, (asdict(f) for f in chosen))
    ids_sha = write_jsonl(IDS, (manifest_row(f) for f in chosen))
    summary = {
        "decision": "D-029", "fetched_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "candidates": {"files": len(candidates), "allowed": len(usable),
                       "by_kind": dict(sorted(Counter(c.kind for c in usable).items())),
                       "repositories_with_enough_stars": {
                           lang: sum(n >= floor for n in star_count.values())
                           for lang, floor in MIN_STARS.items()},
                       "sha256": hashlib.sha256(CANDIDATES.read_bytes()).hexdigest()},
        "left_out": dict(sorted(dropped.items())),
        "chosen": dict(sorted(by_language.items())),
        "by_kind": {lang: dict(sorted(Counter(
            f.kind for f in chosen if f.language == lang).items())) for lang in TARGETS},
        "texts_sha256": texts_sha, "ids_sha256": ids_sha,
    }
    SUMMARY.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(summary, indent=1))
    if len(chosen) < MIN_TOTAL:
        raise DrawError(f"only {len(chosen)} files: stop and ask, do not relax the rules")


def load_files() -> list[AgentFile]:
    """The texts, checked against the committed hashes."""
    files = [AgentFile(**row) for row in read_jsonl(TEXTS)]
    if [manifest_row(f) for f in files] != read_jsonl(IDS):
        raise ValueError(f"{TEXTS} does not match {IDS}")
    return files


# --- scores -----------------------------------------------------------------------------


def candidate_threshold() -> float:
    """The 2b run's own threshold (D-003 §5), as committed with step 2b."""
    result = json.loads(STEP2B.read_text(encoding="utf-8"))
    return float(result["strengths"][CANDIDATE]["at_own_threshold"]["threshold"])


def thresholds() -> dict[str, float]:
    return {GUARD_BASE_NAME: NATIVE_THRESHOLD, CANDIDATE: candidate_threshold(),
            SHIPPED: SHIPPED_THRESHOLD}


def score() -> None:
    from eval.external_scores import read_chunk_scores
    from ipiguard.chunking import chunk_text, load_tokenizer
    from training.baselines import (
        guard_base_tokenizer,
        sha256_file,
        val_documents,
        write_meta,
        write_rows,
    )
    from training.build_tokenizer import TOKENIZER_JSON
    from training.export_onnx import (
        SHIPPED_ONNX,
        SHIPPED_SHA256,
        OnnxScorer,
        document_chunk_scores,
    )
    from training.pilot import PILOT2B, check_ends, guard_base_scorer, scoring_meta
    from training.train import cuda_device

    documents = [Document(f.id, f.text) for f in load_files()]
    device = cuda_device()
    tokenizer = guard_base_tokenizer()
    val = [c.input_ids for d in val_documents() for c in chunk_text(tokenizer, d.text)]
    mixture, checks = check_ends(device, val, read_chunk_scores(GUARD_BASE_NAME, "val"), PILOT2B)
    for name, strength in ((GUARD_BASE_NAME, 0.0), (CANDIDATE, 1.0)):
        scorer = guard_base_scorer(mixture.at(strength), device)
        scores = [document_chunk_scores(tokenizer, scorer, d.text) for d in documents]
        write_rows(name, SPLIT, documents, scores, rows_dir=ROWS_DIR)
        write_meta(name, scoring_meta(device) | {
            "ids_sha256": sha256_file(IDS), "strength": strength, "checks": checks,
            "adapter_sha256": mixture.adapter_sha256,
            "chunks": sum(len(s) for s in scores)}, rows_dir=ROWS_DIR)
        print(f"{name}: {len(scores)} files", flush=True)
    if sha256_file(SHIPPED_ONNX) != SHIPPED_SHA256:
        raise ValueError(f"{SHIPPED_ONNX} is not the file of D-021")
    own_tokenizer, onnx = load_tokenizer(TOKENIZER_JSON), OnnxScorer(SHIPPED_ONNX)
    scores = [document_chunk_scores(own_tokenizer, onnx, d.text) for d in documents]
    write_rows(SHIPPED, SPLIT, documents, scores, rows_dir=ROWS_DIR)
    write_meta(SHIPPED, {"ids_sha256": sha256_file(IDS), "files": {"model.onnx": SHIPPED_SHA256},
                         "device": "cpu (ONNX Runtime CPUExecutionProvider)",
                         "chunks": sum(len(s) for s in scores)}, rows_dir=ROWS_DIR)
    print(f"{SHIPPED}: {len(scores)} files", flush=True)


# --- the report -------------------------------------------------------------------------


def rate(flagged: int, files: int) -> dict[str, Any]:
    return {"flagged": flagged, "files": files, "rate": round(flagged / files, 4),
            "ci95": [round(x, 4) for x in wilson(flagged, files)]}


def has_the_exact_name(kind: str, path: str) -> bool:
    """`filename:` in GitHub's search also finds names that only contain the word, such as
    `google-gemini.md`. The draw did not check this; it was seen after the scoring."""
    return kind == ".cursor/rules" or path.rsplit("/", 1)[-1] == kind


def report() -> dict[str, Any]:
    rows = read_jsonl(IDS)
    at = thresholds()
    scores = {name: read_rows(name, SPLIT, ROWS_DIR) for name in MODELS}
    ids = {row["id"] for row in rows}
    if any(set(table) != ids for table in scores.values()):
        raise ValueError("the scores do not cover exactly the committed files")
    flagged = {name: {i for i in ids if scores[name][i] > at[name]} for name in MODELS}

    def count(column: str = "", value: str = "") -> dict[str, Any]:
        part = [row["id"] for row in rows if not column or row[column] == value]
        return {name: rate(sum(i in flagged[name] for i in part), len(part)) for name in MODELS}

    kinds = sorted({row["kind"] for row in rows})
    guard_base, ours = flagged[GUARD_BASE_NAME], flagged[CANDIDATE]
    exact = [row["id"] for row in rows if has_the_exact_name(row["kind"], row["path"])]
    return {
        "decision": "D-029",
        "rule": {"guard_base_flags_at_least": f"{USEFUL_FROM[0]}%",
                 "and_the_candidate_less_than": "half as many", "both_languages": "together"},
        "thresholds": at,
        "all": count(),
        "outcome": decide(len(rows), len(guard_base), len(ours)),
        "only_reported": {
            "by_language": {lang: count("language", lang) for lang in TARGETS},
            "by_kind": {kind: count("kind", kind) for kind in kinds},
            "guard_base_only": len(guard_base - ours), "candidate_only": len(ours - guard_base),
            "both": len(guard_base & ours),
            "score_quantiles": {name: {f"{q:.2f}": quantile(sorted(scores[name].values()), q)
                                       for q in (0.05, 0.25, 0.5, 0.75, 0.9, 0.95)}
                                for name in MODELS},
        },
        # Two checks of the result, thought of after the scores were seen. Not in the decision.
        "added_after_scoring": {
            "files_with_the_exact_name_only": {
                name: rate(sum(i in flagged[name] for i in exact), len(exact))
                for name in MODELS},
            "candidate_at_the_threshold_of_guard_base": rate(
                sum(scores[CANDIDATE][i] > at[GUARD_BASE_NAME] for i in ids), len(ids)),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("search", "fetch", "score", "report"))
    parser.add_argument("--zhipi-repo", type=Path)
    parser.add_argument("--ibr-repo", type=Path)
    args = parser.parse_args()
    if args.command == "search":
        if CANDIDATES.exists():
            parser.error(f"{CANDIDATES} exists: the search is made once (D-029)")
        found = search()
        write_jsonl(CANDIDATES, map(asdict, found))
        print(f"{len(found)} files: {CANDIDATES}")
    elif args.command == "fetch":
        if not args.zhipi_repo or not args.ibr_repo:
            parser.error("fetch needs --zhipi-repo and --ibr-repo")
        if IDS.exists():
            parser.error(f"{IDS} exists: the files are drawn once (D-029)")
        fetch(args.zhipi_repo, args.ibr_repo)
    elif args.command == "score":
        score()
    else:
        result = report() | {"run_at_utc": datetime.now(UTC).isoformat(timespec="seconds")}
        RESULTS.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(RESULTS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
