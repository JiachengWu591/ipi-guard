"""Fetch real benign text from GitHub repositories: issues and READMEs.

    uv run python -m training.real_text check                  # check the registry only
    uv run python -m training.real_text probe --set dev        # counts only, keeps no text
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
- Without a token GitHub allows 60 core requests and 10 search requests per minute-ish
  windows (60 per hour core, 10 per minute search). A set of a dozen repositories needs
  about 20 search requests and a dozen core requests, so no token is needed. With
  `--token-env NAME` the token is read from that environment variable; it is never
  printed or written anywhere.

Kinds of text: `issue` and `readme` are implemented. `docs` (files from a documentation
folder) is reserved for the expanded English test set of P4 and not implemented yet;
asking for it is an error rather than a silent skip.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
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
KINDS = ("issue", "readme", "docs")
IMPLEMENTED_KINDS = ("issue", "readme")
LANGUAGES = ("en", "zh")

MAX_CHARS = 20_000  # longer texts are mostly pasted logs; skipped and counted
MIN_BODY_CHARS = 20
SEARCH_PAGE = 100
MAX_SEARCH_PAGES = 5
SEARCH_INTERVAL_S = 7.0  # 10 search requests per minute without a token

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


@dataclass(frozen=True)
class TextSet:
    name: str
    status: str
    cutoff: str | None
    targets: dict[str, int]
    sources: tuple[Source, ...]
    fetched_by: str | None = None


@dataclass(frozen=True)
class Registry:
    sets: dict[str, TextSet]
    excluded: dict[str, str]  # repo (lower case) -> why

    def owner_of(self, repo: str) -> str | None:
        """The set that lists `repo`, or None."""
        key = repo.lower()
        for text_set in self.sets.values():
            if any(source.repo.lower() == key for source in text_set.sources):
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
    return Source(repo, language, kinds, max_issues)


def parse_registry(raw: dict[str, Any]) -> Registry:
    """Parse and check the registry. Every rule here is a hard error."""
    sets = {}
    for name, body in raw["sets"].items():
        sources = tuple(
            _source(item, f"set {name}, repo {i}") for i, item in enumerate(body["repos"])
        )
        sets[name] = TextSet(
            name=name,
            status=str(body["status"]),
            cutoff=body.get("cutoff"),
            targets={str(k): int(v) for k, v in body.get("targets", {}).items()},
            sources=sources,
            fetched_by=body.get("fetched_by"),
        )
    excluded = {}
    for item in raw["excluded"]:
        repo = item["repo"]
        if not _REPO.fullmatch(repo):
            raise RegistryError(f"excluded repo must look like owner/name, got {repo!r}")
        excluded[repo.lower()] = str(item["why"])

    seen: dict[str, str] = {}
    for text_set in sets.values():
        for source in text_set.sources:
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
            except urllib.error.URLError as error:
                if attempt < 2:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise FetchError(f"GET {url}: {error.reason}") from error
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


def fetch_readme(get_json: GetJson, source: Source, set_name: str, tally: Tally) -> list[Record]:
    tally.seen[source.repo] += 1
    result = get_json(f"{API}/repos/{source.repo}/readme")
    text = base64.b64decode(result["content"]).decode("utf-8", errors="replace").strip()
    if len(text) > MAX_CHARS:
        tally.skip(source.repo, "readme_too_long")
        return []
    language = detect_language(text)
    if language not in LANGUAGES:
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


def fetch_set(
    get_json: GetJson,
    text_set: TextSet,
    pause: Callable[[float], None] = time.sleep,
) -> tuple[list[Record], Tally]:
    if text_set.fetched_by:
        raise RegistryError(f"set {text_set.name} is fetched by {text_set.fetched_by}")
    if text_set.cutoff is None:
        raise RegistryError(f"set {text_set.name} has no cutoff date")
    records: list[Record] = []
    tally = Tally()
    for index, source in enumerate(text_set.sources):
        not_ready = [kind for kind in source.kinds if kind not in IMPLEMENTED_KINDS]
        if not_ready:
            raise NotImplementedError(f"{source.repo}: kinds {not_ready} are not implemented")
        if index:
            pause(SEARCH_INTERVAL_S)
        if "issue" in source.kinds:
            records += fetch_issues(get_json, source, text_set.name, text_set.cutoff, tally, pause)
        if "readme" in source.kinds:
            records += fetch_readme(get_json, source, text_set.name, tally)
    for record in records:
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
        "targets_met": all(by_language[lang] >= n for lang, n in text_set.targets.items()),
        "per_repo": {
            source.repo: {
                "seen": tally.seen[source.repo],
                "kept": tally.kept[source.repo],
                "skipped": dict(sorted(tally.skipped.get(source.repo, Counter()).items())),
            }
            for source in text_set.sources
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
    parser.add_argument("command", choices=["check", "probe", "fetch"])
    parser.add_argument("--set", dest="set_name")
    parser.add_argument("--repos", nargs="*", help="probe: candidate repositories")
    parser.add_argument("--cutoff", help="probe: created before this date (YYYY-MM-DD)")
    parser.add_argument("--token-env", help="read a GitHub token from this environment variable")
    parser.add_argument("--out", type=Path, help="probe: write the counts to this JSON file")
    args = parser.parse_args()

    registry = load_registry()
    if args.command == "check":
        for name, text_set in registry.sets.items():
            print(f"{name}: {len(text_set.sources)} repositories, status {text_set.status}")
        print(f"excluded: {len(registry.excluded)} repositories")
        return

    if args.set_name not in registry.sets:
        raise SystemExit(f"--set must be one of {sorted(registry.sets)}")
    text_set = registry.sets[args.set_name]
    get_json = make_get_json(_token(args.token_env))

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
    records, tally = fetch_set(get_json, text_set)
    write_set(text_set, records, tally)
    result = summary(text_set, records, tally)
    print(json.dumps({k: result[k] for k in ("texts", "by_language", "targets_met")}))
    if not result["targets_met"]:
        raise SystemExit(f"targets not met: {result['targets']}")


if __name__ == "__main__":
    main()
