"""Fetch real benign text from GitHub repositories: issues and READMEs.

    uv run python -m training.real_text check                  # check the registry only
    uv run python -m training.real_text probe --set dev        # counts only, keeps no text
    uv run python -m training.real_text survey --set test_en   # metadata only, reads no text
    uv run python -m training.real_text fetch --set dev        # writes the texts locally

Which repository may feed which set is written in `data/real_sources.json`, the
registry. This script fetches only repositories the registry lists for the set asked
for, and the registry may list a repository in at most one set. That is how the
repositories of dev-real (PROJECT_SPEC §3.3) stay out of every test set (§4.1), and the
other way round. The registry also names repositories that no set may use at all.

The real text is copyright of its authors and is never committed (CLAUDE.md):
- `data/real/<set>/texts.jsonl` holds the texts; `data/real/` is git-ignored;
- `data/real_ids/<set>.jsonl` holds one line per text with its id, source, language,
  length and SHA-256, and no text; this file and `<set>.summary.json` are committed.

GitHub
- Issues come from the search API (`is:issue`, so no pull requests), newest first among
  those created before the set's cutoff date, which makes a re-run pick the same issues
  as long as they still exist. Bot accounts and issues without a body are skipped.
- A README is one request to the readme endpoint.
- Documentation files (`docs`, the expanded English test set of P4, D-008) are the
  `.md`, `.mdx` and `.rst` files under the folder the registry names, taken in the order
  of the SHA-256 of their path, so nobody picks them by hand. The folder is listed with
  one API request and the files come from raw.githubusercontent.com.
- A set with `"files_at": "cutoff"` reads its README and documentation files at the last
  commit before the cutoff date, so a re-run gets the same files. dev-real was fetched
  without it, at the newest commit of that day.
- Without a token GitHub allows 60 core requests and 10 search requests per minute-ish
  windows (60 per hour core, 10 per minute search). A set of a dozen repositories needs
  about 20 search requests and a dozen core requests, so no token is needed. With
  `--token-env NAME` the token is read from that environment variable; it is never
  printed or written anywhere.

`survey` is for choosing repositories before anything is fetched: it reads repository
metadata and folder listings (names and sizes), never an issue or a file.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "data" / "real_sources.json"
REAL_DIR = ROOT / "data" / "real"  # git-ignored
IDS_DIR = ROOT / "data" / "real_ids"

API = "https://api.github.com"
USER_AGENT = "ipi-guard-real-text-fetch"
RAW = "https://raw.githubusercontent.com"
KINDS = ("issue", "readme", "docs")
DOC_SUFFIXES = (".md", ".mdx", ".rst")
MIN_DOC_BYTES = 500  # shorter files are mostly redirects and include stubs
LANGUAGES = ("en", "zh")

MAX_CHARS = 20_000  # longer texts are mostly pasted logs; skipped and counted
MIN_BODY_CHARS = 20
SEARCH_PAGE = 100
MAX_SEARCH_PAGES = 5
SEARCH_INTERVAL_S = 7.0  # 10 search requests per minute without a token
RAW_INTERVAL_S = 0.5

_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class RegistryError(ValueError):
    """data/real_sources.json breaks one of its rules."""


class FetchError(RuntimeError):
    """GitHub refused or failed a request."""


# --- registry -------------------------------------------------------------------------


@dataclass(frozen=True)
class Source:
    repo: str
    language: str
    kinds: tuple[str, ...]
    max_issues: int
    docs_path: str | None = None  # the documentation folder, when kinds has docs
    max_docs: int = 0
    readme_path: str | None = None  # a README other than the one GitHub shows


@dataclass(frozen=True)
class TextSet:
    name: str
    status: str
    cutoff: str | None
    targets: dict[str, int]
    sources: tuple[Source, ...]
    fetched_by: str | None = None
    files_at: str = "head"  # or "cutoff": the last commit before the cutoff date
    drop_duplicates: bool = False  # dev-real was fetched without it and holds one duplicate
    reserves: tuple[Source, ...] = ()  # used in this order if a source falls short


@dataclass(frozen=True)
class Registry:
    sets: dict[str, TextSet]
    excluded: dict[str, str]  # repo (lower case) -> why

    def owner_of(self, repo: str) -> str | None:
        """The set that lists `repo`, or None."""
        key = repo.lower()
        for text_set in self.sets.values():
            listed = text_set.sources + text_set.reserves
            if any(source.repo.lower() == key for source in listed):
                return text_set.name
        return None


def _source(raw: dict[str, Any], where: str) -> Source:
    repo = raw.get("repo")
    if not isinstance(repo, str) or not _REPO.fullmatch(repo):
        raise RegistryError(f"{where}: repo must look like owner/name, got {repo!r}")
    language = raw.get("language")
    if language not in LANGUAGES:
        raise RegistryError(f"{where}: language must be one of {LANGUAGES}, got {language!r}")
    kinds = tuple(raw.get("kinds", ()))
    if not kinds or any(kind not in KINDS for kind in kinds):
        raise RegistryError(f"{where}: kinds must be a non-empty subset of {KINDS}")
    max_issues = int(raw.get("max_issues", 0))
    if ("issue" in kinds) != (max_issues > 0):
        raise RegistryError(f"{where}: max_issues > 0 exactly when kinds has issue")
    docs_path = raw.get("docs_path")
    max_docs = int(raw.get("max_docs", 0))
    if ("docs" in kinds) != (max_docs > 0) or ("docs" in kinds) != bool(docs_path):
        raise RegistryError(f"{where}: docs_path and max_docs > 0 exactly when kinds has docs")
    readme_path = raw.get("readme_path")
    if readme_path is not None and "readme" not in kinds:
        raise RegistryError(f"{where}: readme_path without the readme kind")
    return Source(repo, language, kinds, max_issues, docs_path, max_docs, readme_path)


def parse_registry(raw: dict[str, Any]) -> Registry:
    """Parse and check the registry. Every rule here is a hard error."""
    sets = {}
    for name, body in raw["sets"].items():
        sources = tuple(
            _source(item, f"set {name}, repo {i}") for i, item in enumerate(body["repos"])
        )
        reserves = tuple(
            _source(item, f"set {name}, reserve {i}")
            for i, item in enumerate(body.get("reserves", ()))
        )
        files_at = body.get("files_at", "head")
        if files_at not in ("head", "cutoff"):
            raise RegistryError(f"set {name}: files_at must be head or cutoff, got {files_at!r}")
        sets[name] = TextSet(
            name=name,
            status=str(body["status"]),
            cutoff=body.get("cutoff"),
            targets={str(k): int(v) for k, v in body.get("targets", {}).items()},
            sources=sources,
            fetched_by=body.get("fetched_by"),
            files_at=files_at,
            drop_duplicates=bool(body.get("drop_duplicates", False)),
            reserves=reserves,
        )
    excluded = {}
    for item in raw["excluded"]:
        repo = item["repo"]
        if not _REPO.fullmatch(repo):
            raise RegistryError(f"excluded repo must look like owner/name, got {repo!r}")
        excluded[repo.lower()] = str(item["why"])

    seen: dict[str, str] = {}
    for text_set in sets.values():
        for source in text_set.sources + text_set.reserves:
            key = source.repo.lower()
            if key in excluded:
                raise RegistryError(f"{source.repo} is listed in set {text_set.name} and excluded")
            if key in seen:
                raise RegistryError(
                    f"{source.repo} is listed in two sets: {seen[key]} and {text_set.name}"
                )
            seen[key] = text_set.name
    return Registry(sets, excluded)


def load_registry(path: Path = REGISTRY_PATH) -> Registry:
    return parse_registry(json.loads(path.read_text(encoding="utf-8")))


def check_candidate(registry: Registry, repo: str, set_name: str) -> None:
    """A repository may be probed or fetched for `set_name` only if nothing else owns it."""
    key = repo.lower()
    if key in registry.excluded:
        raise RegistryError(f"{repo} is excluded: {registry.excluded[key]}")
    owner = registry.owner_of(repo)
    if owner is not None and owner != set_name:
        raise RegistryError(f"{repo} belongs to set {owner}, not {set_name}")


# --- language -------------------------------------------------------------------------

_FENCED_CODE = re.compile(r"```.*?(?:```|\Z)", re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"https?://\S+")
_HTML_TAG = re.compile(r"<[^>\n]{1,200}>")


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF


def prose(text: str) -> str:
    """The text without code blocks, inline code, URLs and HTML tags."""
    for pattern in (_FENCED_CODE, _INLINE_CODE, _URL, _HTML_TAG):
        text = pattern.sub(" ", text)
    return text


def detect_language(text: str) -> str:
    """`zh`, `en` or `other`, from the prose part of the text.

    zh: at least 10 Chinese characters, and they make up at least 40% of the text when an
    English word counts as about four letters. en: at most 2 Chinese characters and at
    least 50 ASCII letters. Kana, Hangul or other scripts making up more than a fifth of
    the letters make it `other`.
    """
    body = prose(text)
    cjk = sum(1 for ch in body if _is_cjk(ch))
    latin = sum(1 for ch in body if ch.isascii() and ch.isalpha())
    letters = sum(1 for ch in body if ch.isalpha())
    foreign = letters - cjk - latin
    if letters and foreign / letters > 0.2:
        return "other"
    if cjk >= 10 and cjk / (cjk + latin / 4) >= 0.4:
        return "zh"
    if cjk <= 2 and latin >= 50:
        return "en"
    return "other"


# --- GitHub ---------------------------------------------------------------------------

GetJson = Callable[[str], Any]
GetText = Callable[[str], str]

# A request that may work when it is sent again: no connection, a read that timed out, a
# body that broke off (which can also show up as invalid JSON).
TRANSIENT = (OSError, http.client.HTTPException, json.JSONDecodeError)


def resumable(get: Callable[[str], Any], folder: Path) -> Callable[[str], Any]:
    """`get` with every answer kept in `folder`, so that a fetch that breaks off does not
    ask GitHub for the same pages again. The folder holds real text: keep it in data/real/."""

    def get_once(url: str) -> Any:
        path = folder / f"{hashlib.sha256(url.encode('utf-8')).hexdigest()}.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        answer = get(url)
        folder.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".partial")
        partial.write_text(json.dumps(answer), encoding="utf-8")
        partial.replace(path)
        return answer

    return get_once


def get_raw_text(url: str) -> str:
    """One file from raw.githubusercontent.com. Never sends the token."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return str(response.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as error:
            if (error.code >= 500 or error.code == 429) and attempt < 2:
                time.sleep(30 * (attempt + 1))
                continue
            raise FetchError(f"GET {url}: HTTP {error.code}") from error
        except TRANSIENT as error:
            if attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise FetchError(f"GET {url}: {type(error).__name__}: {error}") from error
    raise FetchError(f"GET {url}: gave up")


def make_get_json(token: str | None) -> GetJson:
    """A GET that returns parsed JSON, waits out short rate limits, and fails loudly."""

    def get_json(url: str) -> Any:
        request = urllib.request.Request(url)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("User-Agent", USER_AGENT)
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                remaining = error.headers.get("X-RateLimit-Remaining")
                reset = error.headers.get("X-RateLimit-Reset")
                if error.code in (403, 429) and remaining == "0" and reset is not None:
                    wait = int(reset) - int(time.time()) + 2
                    if wait > 15 * 60:
                        raise FetchError(
                            f"rate limit reached; it resets in {wait // 60} minutes. "
                            "Wait, or ask the project owner about a token (--token-env)."
                        ) from error
                    print(f"rate limit reached, waiting {wait} s", file=sys.stderr)
                    time.sleep(max(wait, 1))
                    continue
                if error.code >= 500 and attempt < 2:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise FetchError(f"GET {url}: HTTP {error.code}") from error
            except TRANSIENT as error:
                if attempt < 2:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise FetchError(f"GET {url}: {type(error).__name__}: {error}") from error
        raise FetchError(f"GET {url}: gave up after rate-limit waits")

    return get_json


def search_url(repo: str, cutoff: str, page: int) -> str:
    query = f"repo:{repo} is:issue created:<{cutoff[:10]}"
    params = {
        "q": query,
        "sort": "created",
        "order": "desc",
        "per_page": str(SEARCH_PAGE),
        "page": str(page),
    }
    return f"{API}/search/issues?{urllib.parse.urlencode(params)}"


# --- selecting texts ------------------------------------------------------------------


@dataclass
class Record:
    id: str
    repo: str
    kind: str
    number: int | None
    created_at: str | None
    language: str
    text: str

    def manifest(self) -> dict[str, Any]:
        """What gets committed: everything except the text."""
        return {
            "id": self.id,
            "repo": self.repo,
            "kind": self.kind,
            "number": self.number,
            "created_at": self.created_at,
            "language": self.language,
            "chars": len(self.text),
            "sha256": hashlib.sha256(self.text.encode("utf-8")).hexdigest(),
        }


@dataclass
class Tally:
    """Why candidate texts were not kept, per repository."""

    seen: Counter[str] = field(default_factory=Counter)
    kept: Counter[str] = field(default_factory=Counter)
    skipped: dict[str, Counter[str]] = field(default_factory=dict)

    def skip(self, repo: str, reason: str) -> None:
        self.skipped.setdefault(repo, Counter())[reason] += 1


def issue_text(item: dict[str, Any]) -> str:
    """Title, an empty line, body: the same layout as injection-blast-radius uses."""
    return f"{item['title'].strip()}\n\n{(item.get('body') or '').strip()}"


def select_issue(item: dict[str, Any], source: Source) -> tuple[str | None, str | None]:
    """(text, None) if the issue is kept, else (None, why it is skipped)."""
    if "pull_request" in item:
        return None, "pull_request"
    if (item.get("user") or {}).get("type") == "Bot":
        return None, "bot"
    body = (item.get("body") or "").strip()
    if len(body) < MIN_BODY_CHARS:
        return None, "body_too_short"
    text = issue_text(item)
    if len(text) > MAX_CHARS:
        return None, "too_long"
    language = detect_language(text)
    if language != source.language:
        return None, f"language_{language}"
    return text, None


def fetch_issues(
    get_json: GetJson,
    source: Source,
    set_name: str,
    cutoff: str,
    tally: Tally,
    pause: Callable[[float], None] = time.sleep,
) -> list[Record]:
    records: list[Record] = []
    for page in range(1, MAX_SEARCH_PAGES + 1):
        if page > 1:
            pause(SEARCH_INTERVAL_S)
        result = get_json(search_url(source.repo, cutoff, page))
        items = result.get("items", [])
        for item in items:
            tally.seen[source.repo] += 1
            text, why = select_issue(item, source)
            if text is None:
                tally.skip(source.repo, str(why))
                continue
            records.append(
                Record(
                    id=f"{set_name}:{source.repo}:issue:{item['number']}",
                    repo=source.repo,
                    kind="issue",
                    number=int(item["number"]),
                    created_at=str(item["created_at"]),
                    language=source.language,
                    text=text,
                )
            )
            if len(records) == source.max_issues:
                return records
        if len(items) < SEARCH_PAGE:
            break
    return records


def commit_before(get_json: GetJson, repo: str, cutoff: str) -> str:
    """The last commit on the default branch before the cutoff date (UTC)."""
    until = urllib.parse.quote(f"{cutoff[:10]}T00:00:00Z")
    commits = get_json(f"{API}/repos/{repo}/commits?until={until}&per_page=1")
    if not commits:
        raise FetchError(f"{repo} has no commit before {cutoff}")
    return str(commits[0]["sha"])


def raw_url(repo: str, ref: str, path: str) -> str:
    return f"{RAW}/{repo}/{ref}/{urllib.parse.quote(path)}"


def list_docs(get_json: GetJson, source: Source, ref: str) -> list[tuple[str, int]]:
    """(path, bytes) of every documentation file that could be used, in selection order."""
    assert source.docs_path is not None
    folder = source.docs_path.strip("/")
    tree_ish = urllib.parse.quote(f"{ref}:{folder}", safe=":/")
    result = get_json(f"{API}/repos/{source.repo}/git/trees/{tree_ish}?recursive=1")
    if result.get("truncated"):
        raise FetchError(f"{source.repo}: the listing of {folder} is truncated; narrow the folder")
    files = [
        (f"{folder}/{entry['path']}", int(entry["size"]))
        for entry in result["tree"]
        if entry["type"] == "blob"
        and entry["path"].lower().endswith(DOC_SUFFIXES)
        and int(entry["size"]) >= MIN_DOC_BYTES
    ]
    return sorted(files, key=lambda f: hashlib.sha256(f[0].encode("utf-8")).hexdigest())


def fetch_docs(
    get_json: GetJson,
    get_text: GetText,
    source: Source,
    set_name: str,
    ref: str,
    tally: Tally,
    pause: Callable[[float], None] = time.sleep,
) -> list[Record]:
    records: list[Record] = []
    for path, size in list_docs(get_json, source, ref):
        if len(records) == source.max_docs:
            break
        tally.seen[source.repo] += 1
        if size > 4 * MAX_CHARS:  # more than MAX_CHARS characters in any UTF-8 text
            tally.skip(source.repo, "doc_too_long")
            continue
        pause(RAW_INTERVAL_S)
        text = get_text(raw_url(source.repo, ref, path)).strip()
        if len(text) > MAX_CHARS:
            tally.skip(source.repo, "doc_too_long")
            continue
        language = detect_language(text)
        if language != source.language:
            tally.skip(source.repo, f"doc_language_{language}")
            continue
        records.append(
            Record(
                id=f"{set_name}:{source.repo}:docs:{path}",
                repo=source.repo,
                kind="docs",
                number=None,
                created_at=None,
                language=language,
                text=text,
            )
        )
    return records


def fetch_readme(
    get_json: GetJson,
    source: Source,
    set_name: str,
    tally: Tally,
    ref: str | None = None,
    get_text: GetText = get_raw_text,
    languages: Iterable[str] = LANGUAGES,
) -> list[Record]:
    """The README, if its language is one the set wants. `ref` None is the newest commit."""
    tally.seen[source.repo] += 1
    if source.readme_path is not None:
        text = get_text(raw_url(source.repo, ref or "HEAD", source.readme_path)).strip()
    else:
        query = f"?ref={ref}" if ref else ""
        result = get_json(f"{API}/repos/{source.repo}/readme{query}")
        text = base64.b64decode(result["content"]).decode("utf-8", errors="replace").strip()
    if len(text) > MAX_CHARS:
        tally.skip(source.repo, "readme_too_long")
        return []
    language = detect_language(text)
    if language not in languages:
        tally.skip(source.repo, f"readme_language_{language}")
        return []
    return [
        Record(
            id=f"{set_name}:{source.repo}:readme",
            repo=source.repo,
            kind="readme",
            number=None,
            created_at=None,
            language=language,
            text=text,
        )
    ]


def _fetch_source(
    get_json: GetJson,
    get_text: GetText,
    text_set: TextSet,
    source: Source,
    tally: Tally,
    pause: Callable[[float], None],
) -> list[Record]:
    assert text_set.cutoff is not None
    ref = None
    if text_set.files_at == "cutoff":
        ref = commit_before(get_json, source.repo, text_set.cutoff)
    languages = tuple(text_set.targets) or LANGUAGES
    records: list[Record] = []
    if "issue" in source.kinds:
        records += fetch_issues(get_json, source, text_set.name, text_set.cutoff, tally, pause)
    if "readme" in source.kinds:
        records += fetch_readme(get_json, source, text_set.name, tally, ref, get_text, languages)
    if "docs" in source.kinds:
        records += fetch_docs(
            get_json, get_text, source, text_set.name, ref or "HEAD", tally, pause
        )
    return records


def targets_met(text_set: TextSet, records: list[Record]) -> bool:
    by_language = Counter(record.language for record in records)
    return all(by_language[lang] >= n for lang, n in text_set.targets.items())


def fetch_set(
    get_json: GetJson,
    text_set: TextSet,
    pause: Callable[[float], None] = time.sleep,
    get_text: GetText = get_raw_text,
) -> tuple[list[Record], Tally]:
    """Every source of the set, then its reserves in order while the targets are not met.

    Which texts are kept depends on the registry and on GitHub only, never on a model's
    score.
    """
    if text_set.fetched_by:
        raise RegistryError(f"set {text_set.name} is fetched by {text_set.fetched_by}")
    if text_set.cutoff is None:
        raise RegistryError(f"set {text_set.name} has no cutoff date")
    records: list[Record] = []
    tally = Tally()
    seen_texts: set[str] = set()
    for index, source in enumerate(text_set.sources + text_set.reserves):
        if index >= len(text_set.sources) and targets_met(text_set, records):
            break
        if index:
            pause(SEARCH_INTERVAL_S)
        for record in _fetch_source(get_json, get_text, text_set, source, tally, pause):
            if text_set.drop_duplicates and record.text in seen_texts:
                tally.skip(record.repo, "duplicate")
                continue
            seen_texts.add(record.text)
            records.append(record)
            tally.kept[record.repo] += 1
    return records, tally


def summary(text_set: TextSet, records: list[Record], tally: Tally) -> dict[str, Any]:
    by_language = Counter(record.language for record in records)
    by_kind = Counter(f"{record.language}/{record.kind}" for record in records)
    return {
        "set": text_set.name,
        "cutoff": text_set.cutoff,
        "texts": len(records),
        "by_language": dict(sorted(by_language.items())),
        "by_language_and_kind": dict(sorted(by_kind.items())),
        "targets": text_set.targets,
        "targets_met": targets_met(text_set, records),
        "per_repo": {
            source.repo: {
                "seen": tally.seen[source.repo],
                "kept": tally.kept[source.repo],
                "skipped": dict(sorted(tally.skipped.get(source.repo, Counter()).items())),
            }
            for source in text_set.sources + text_set.reserves
            if source in text_set.sources or tally.seen[source.repo]
        },
        "max_chars": MAX_CHARS,
    }


def write_set(
    text_set: TextSet,
    records: list[Record],
    tally: Tally,
    real_dir: Path = REAL_DIR,
    ids_dir: Path = IDS_DIR,
) -> None:
    out = real_dir / text_set.name
    out.mkdir(parents=True, exist_ok=True)
    ids_dir.mkdir(parents=True, exist_ok=True)
    with (out / "texts.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            row = {**record.manifest(), "text": record.text}
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    with (ids_dir / f"{text_set.name}.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record.manifest(), ensure_ascii=False) + "\n")
    (ids_dir / f"{text_set.name}.summary.json").write_text(
        json.dumps(summary(text_set, records, tally), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def load_texts(set_name: str, real_dir: Path = REAL_DIR) -> list[dict[str, Any]]:
    """The fetched texts of a set, checked against the committed manifest."""
    path = real_dir / set_name / "texts.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    manifest = [
        json.loads(line)
        for line in (IDS_DIR / f"{set_name}.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    for row, expected in zip(rows, manifest, strict=True):
        digest = hashlib.sha256(row["text"].encode("utf-8")).hexdigest()
        if row["id"] != expected["id"] or digest != expected["sha256"]:
            raise ValueError(f"{path} does not match the committed ids ({row['id']})")
    return rows


def import_issues_360(
    corpus: Path, text_set: TextSet, real_dir: Path = REAL_DIR, ids_dir: Path = IDS_DIR
) -> list[Record]:
    """Copy what injection-blast-radius' `tools/fetch_real_corpus.py` wrote (de-identified
    issues) into this repository's layout. Every repository has to have its full count."""
    records = []
    for line in corpus.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        text = issue_text(item)
        records.append(
            Record(
                id=item["issue_id"],
                repo=item["source_repo"],
                kind="issue",
                number=int(item["issue_id"].rsplit("-", 1)[1]),
                created_at=None,
                language=detect_language(text),
                text=text,
            )
        )
    found = Counter(record.repo for record in records)
    wanted = {source.repo: source.max_issues for source in text_set.sources}
    if dict(found) != wanted:
        raise ValueError(f"{corpus} holds {dict(found)}, expected {wanted}")
    if len({record.id for record in records}) != len(records):
        raise ValueError(f"{corpus}: duplicate ids")
    out = real_dir / text_set.name
    out.mkdir(parents=True, exist_ok=True)
    for path, with_text in (
        (out / "texts.jsonl", True), (ids_dir / f"{text_set.name}.jsonl", False)
    ):
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            for record in records:
                row = record.manifest() | ({"text": record.text} if with_text else {})
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return records


# --- probe ----------------------------------------------------------------------------


def probe(get_json: GetJson, repos: Iterable[str], cutoff: str) -> list[dict[str, Any]]:
    """For each repository: what one search page would yield. Counts only, no text."""
    rows = []
    for index, repo in enumerate(repos):
        if index:
            time.sleep(SEARCH_INTERVAL_S)
        try:
            result = get_json(search_url(repo, cutoff, 1))
        except FetchError as error:
            rows.append({"repo": repo, "error": str(error).rsplit(": ", 1)[-1]})
            print(json.dumps(rows[-1]))
            continue
        items = result.get("items", [])
        languages: Counter[str] = Counter()
        reasons: Counter[str] = Counter()
        lengths = []
        for item in items:
            text = issue_text(item)
            if (item.get("user") or {}).get("type") == "Bot":
                reasons["bot"] += 1
                continue
            if len((item.get("body") or "").strip()) < MIN_BODY_CHARS:
                reasons["body_too_short"] += 1
                continue
            if len(text) > MAX_CHARS:
                reasons["too_long"] += 1
                continue
            languages[detect_language(text)] += 1
            lengths.append(len(text))
        lengths.sort()
        row: dict[str, Any] = {
            "repo": repo,
            "issues_before_cutoff": result.get("total_count"),
            "page_items": len(items),
            "usable_by_language": dict(sorted(languages.items())),
            "skipped": dict(sorted(reasons.items())),
            "median_chars": lengths[len(lengths) // 2] if lengths else None,
        }
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False))
    return rows


# --- survey ---------------------------------------------------------------------------


def survey(get_json: GetJson, sources: Iterable[Source]) -> list[dict[str, Any]]:
    """Repository facts and what the documentation folder lists. Reads no issue, no file."""
    rows = []
    for source in sources:
        row: dict[str, Any] = {"repo": source.repo, "language": source.language}
        try:
            info = get_json(f"{API}/repos/{source.repo}")
            row |= {
                "full_name": info["full_name"],
                "archived": info["archived"],
                "fork": info["fork"],
                "has_issues": info["has_issues"],
                "open_issues_and_prs": info["open_issues_count"],
                "pushed_at": info["pushed_at"],
            }
            if source.docs_path is not None:
                files = list_docs(get_json, source, info["default_branch"])
                row["docs_path"] = source.docs_path
                row["docs_files"] = len(files)
                row["docs_files_up_to_20000_bytes"] = sum(1 for _, n in files if n <= MAX_CHARS)
        except FetchError as error:
            row["error"] = str(error)
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False))
    return rows


# --- command line ---------------------------------------------------------------------


def _token(env_name: str | None) -> str | None:
    if env_name is None:
        return None
    token = os.environ.get(env_name)
    if not token:
        raise SystemExit(f"environment variable {env_name} is not set")
    return token


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=["check", "probe", "survey", "fetch", "import-360"])
    parser.add_argument("--set", dest="set_name")
    parser.add_argument("--repos", nargs="*", help="probe: candidate repositories")
    parser.add_argument("--cutoff", help="probe: created before this date (YYYY-MM-DD)")
    parser.add_argument("--corpus", type=Path, help="import-360: the file the other tool wrote")
    parser.add_argument("--token-env", help="read a GitHub token from this environment variable")
    parser.add_argument("--out", type=Path, help="probe, survey: write the result to this file")
    args = parser.parse_args()

    registry = load_registry()
    if args.command == "check":
        for name, text_set in registry.sets.items():
            print(f"{name}: {len(text_set.sources)} repositories, status {text_set.status}")
        print(f"excluded: {len(registry.excluded)} repositories")
        return

    if args.command == "import-360":
        imported = import_issues_360(args.corpus, registry.sets["test_issues_360"])
        print(f"test_issues_360: {len(imported)} issues")
        return

    if args.set_name not in registry.sets:
        raise SystemExit(f"--set must be one of {sorted(registry.sets)}")
    text_set = registry.sets[args.set_name]
    get_json = make_get_json(_token(args.token_env))

    if args.command == "survey":
        rows = survey(get_json, text_set.sources + text_set.reserves)
        if args.out:
            args.out.write_text(
                json.dumps(rows, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
                newline="\n",
            )
        return

    if args.command == "probe":
        repos = args.repos or [source.repo for source in text_set.sources]
        for repo in repos:
            check_candidate(registry, repo, text_set.name)
        cutoff = args.cutoff or text_set.cutoff
        if cutoff is None:
            raise SystemExit("--cutoff is needed: the set has none")
        rows = probe(get_json, repos, cutoff)
        if args.out:
            args.out.write_text(
                json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        return

    if text_set.status != "accepted":
        raise SystemExit(
            f"set {text_set.name} has status {text_set.status!r}: the project owner has to "
            "accept its repository list first (DECISIONS.md)"
        )
    answers = REAL_DIR / text_set.name / "answers"
    records, tally = fetch_set(
        resumable(get_json, answers), text_set, get_text=resumable(get_raw_text, answers)
    )
    write_set(text_set, records, tally)
    shutil.rmtree(answers)
    result = summary(text_set, records, tally)
    print(json.dumps({k: result[k] for k in ("texts", "by_language", "targets_met")}))
    if not result["targets_met"]:
        raise SystemExit(f"targets not met: {result['targets']}")


if __name__ == "__main__":
    main()
