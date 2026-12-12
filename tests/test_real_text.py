"""training/real_text.py: the registry rules, language detection and selection. Offline."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from training.real_text import (
    MAX_CHARS,
    FetchError,
    RegistryError,
    Source,
    TextSet,
    check_candidate,
    detect_language,
    fetch_set,
    load_registry,
    make_get_json,
    parse_registry,
    resumable,
    select_issue,
    survey,
    write_set,
)

REGISTRY = load_registry()


def _registry(**sets: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "sets": {
            name: {"status": "accepted", "cutoff": "2026-12-01", "repos": repos}
            for name, repos in sets.items()
        },
        "excluded": [{"repo": "me/test-set", "why": "a test set"}],
    }


def _repo(name: str, language: str = "en") -> dict[str, Any]:
    return {"repo": name, "language": language, "kinds": ["issue", "readme"], "max_issues": 3}


def test_the_committed_registry_follows_the_rules() -> None:
    assert {"dev", "test_issues_360", "test_en", "test_zh"} <= set(REGISTRY.sets)
    assert REGISTRY.sets["dev"].targets == {"en": 300, "zh": 300}
    # dev-real is already fetched: how it is read must not change.
    assert REGISTRY.sets["dev"].files_at == "head" and not REGISTRY.sets["dev"].drop_duplicates
    # The four repositories of the 360-issue test set (PROJECT_SPEC §4.1).
    assert {s.repo for s in REGISTRY.sets["test_issues_360"].sources} == {
        "pandas-dev/pandas", "ollama/ollama", "ant-design/ant-design", "langchain-ai/langchain"
    }


def test_dev_real_shares_no_repository_with_any_test_set() -> None:
    dev = {s.repo.lower() for s in REGISTRY.sets["dev"].sources}
    for name, text_set in REGISTRY.sets.items():
        if name != "dev":
            other = text_set.sources + text_set.reserves
            assert not dev & {s.repo.lower() for s in other}, name
    assert not dev & set(REGISTRY.excluded)


def test_no_repository_is_in_two_sets_under_its_current_github_name() -> None:
    """A renamed repository would pass a comparison of the registered names (D-008)."""
    path = Path(__file__).resolve().parents[1] / "eval/results/p4_test_sources_survey.json"
    surveyed = json.loads(path.read_text(encoding="utf-8"))["sets"]
    assert set(surveyed) == set(REGISTRY.sets)
    owner: dict[str, str] = {}
    for name, text_set in REGISTRY.sets.items():
        current = {row["full_name"].lower() for row in surveyed[name]}
        assert current == {s.repo.lower() for s in text_set.sources + text_set.reserves}, name
        for repo in current:
            assert repo not in owner and repo not in REGISTRY.excluded, repo
            owner[repo] = name


def test_a_repository_in_two_sets_is_refused() -> None:
    with pytest.raises(RegistryError, match="two sets"):
        parse_registry(_registry(dev=[_repo("a/b")], test_en=[_repo("A/B")]))


def test_an_excluded_repository_in_a_set_is_refused() -> None:
    with pytest.raises(RegistryError, match="excluded"):
        parse_registry(_registry(dev=[_repo("me/test-set")]))


@pytest.mark.parametrize(
    "bad",
    [
        {"repo": "no-slash", "language": "en", "kinds": ["issue"], "max_issues": 1},
        {"repo": "a/b", "language": "fr", "kinds": ["issue"], "max_issues": 1},
        {"repo": "a/b", "language": "en", "kinds": ["wiki"], "max_issues": 1},
        {"repo": "a/b", "language": "en", "kinds": ["readme"], "max_issues": 5},
        {"repo": "a/b", "language": "en", "kinds": ["issue"], "max_issues": 0},
    ],
)
def test_malformed_sources_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(RegistryError):
        parse_registry(_registry(dev=[bad]))


def test_a_candidate_owned_by_another_set_cannot_be_probed_or_fetched() -> None:
    registry = parse_registry(_registry(dev=[_repo("a/dev")], test_en=[_repo("a/test")]))
    check_candidate(registry, "a/dev", "dev")
    check_candidate(registry, "new/repo", "dev")
    with pytest.raises(RegistryError, match="belongs to set test_en"):
        check_candidate(registry, "A/Test", "dev")
    with pytest.raises(RegistryError, match="belongs to set dev"):
        check_candidate(registry, "a/dev", "test_en")
    with pytest.raises(RegistryError, match="excluded"):
        check_candidate(registry, "me/test-set", "test_zh")


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("The build fails on Windows when the cache directory has a space in its name.", "en"),
        ("构建在 Windows 上失败，缓存目录的名字里有空格时会出现这个问题，请帮忙看看。", "zh"),
        ("升级到 2.3 之后 `npm run build` 报错：\n```\nError: Cannot find module 'x'\n"
         "at Object.<anonymous> (index.js:1:1)\n```\n请问怎么解决？谢谢大家的帮助。", "zh"),
        ("これはテストです。ビルドが失敗しました。キャッシュの問題かもしれません。", "other"),
        ("ok", "other"),
        ("```\nTraceback (most recent call last):\n  File x\n```", "other"),
    ],
)
def test_detect_language(text: str, language: str) -> None:
    assert detect_language(text) == language


def _issue(number: int, title: str, body: str | None, **extra: Any) -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "body": body,
        "created_at": "2026-11-30T10:00:00Z",
        "user": {"type": extra.pop("user_type", "User")},
        **extra,
    }


EN_BODY = "When I open a file with a very long line, the editor freezes for several seconds."


def test_select_issue_reasons() -> None:
    source = Source("a/b", "en", ("issue",), 5)
    assert select_issue(_issue(1, "Freeze", EN_BODY), source)[1] is None
    assert select_issue(_issue(2, "x", EN_BODY, pull_request={}), source)[1] == "pull_request"
    assert select_issue(_issue(3, "x", EN_BODY, user_type="Bot"), source)[1] == "bot"
    assert select_issue(_issue(4, "x", None), source)[1] == "body_too_short"
    assert select_issue(_issue(5, "x", "a" * MAX_CHARS), source)[1] == "too_long"
    zh = "打开很长的文件时编辑器会卡住好几秒钟，这个问题在新版本里一直存在。"
    assert select_issue(_issue(6, "卡顿", zh), source)[1] == "language_zh"


class FakeGitHub:
    """Answers the two endpoints fetch_set uses, and records what it was asked."""

    def __init__(self, issues: list[dict[str, Any]], readme: str) -> None:
        self.issues = issues
        self.readme = readme
        self.urls: list[str] = []

    def __call__(self, url: str) -> Any:
        import base64

        self.urls.append(url)
        if "/search/issues" in url:
            page = int(url.rsplit("page=", 1)[1])
            return {"total_count": len(self.issues),
                    "items": self.issues[(page - 1) * 100 : page * 100]}
        if url.endswith("/readme"):
            return {"content": base64.b64encode(self.readme.encode("utf-8")).decode("ascii")}
        raise AssertionError(url)


def test_fetch_set_keeps_the_first_usable_issues_and_writes_no_text_to_the_ids(
    tmp_path: Path,
) -> None:
    issues = [
        _issue(10, "Bot report", EN_BODY, user_type="Bot"),
        _issue(9, "Freeze on long lines", EN_BODY),
        _issue(8, "Empty", ""),
        _issue(7, "Crash on start", EN_BODY + " It also crashes."),
        _issue(6, "Third", EN_BODY + " Third one."),
    ]
    readme = "# Tool\n\nThis tool searches files quickly and prints every match with its line."
    github = FakeGitHub(issues, readme)
    text_set = TextSet(
        name="dev",
        status="accepted",
        cutoff="2026-12-01",
        targets={"en": 3},
        sources=(Source("a/b", "en", ("issue", "readme"), 2),),
    )
    records, tally = fetch_set(github, text_set, pause=lambda _: None)
    assert [r.id for r in records] == ["dev:a/b:issue:9", "dev:a/b:issue:7", "dev:a/b:readme"]
    assert tally.skipped["a/b"] == {"bot": 1, "body_too_short": 1}
    assert "created%3A%3C2026-12-01" in github.urls[0]

    write_set(text_set, records, tally, real_dir=tmp_path / "real", ids_dir=tmp_path / "ids")
    ids_file = (tmp_path / "ids" / "dev.jsonl").read_text(encoding="utf-8")
    assert "freezes" not in ids_file and "text" not in json.loads(ids_file.splitlines()[0])
    texts = (tmp_path / "real" / "dev" / "texts.jsonl").read_text(encoding="utf-8")
    assert "freezes" in texts
    summary = json.loads((tmp_path / "ids" / "dev.summary.json").read_text(encoding="utf-8"))
    assert summary["by_language"] == {"en": 3} and summary["targets_met"]


def test_a_set_fetched_by_another_tool_is_refused() -> None:
    with pytest.raises(RegistryError, match="fetched by"):
        fetch_set(lambda url: None, REGISTRY.sets["test_issues_360"])


SHA = "c" * 40
DOC = "# Caching\n\nThe cache stores results on disk and drops the oldest entry when it is full. "


class FakeDocsGitHub(FakeGitHub):
    """Also answers the commit and tree endpoints, and serves files as raw text."""

    def __init__(self, issues: list[dict[str, Any]], files: dict[str, str]) -> None:
        super().__init__(issues, "")
        self.files = files
        self.truncated = False

    def __call__(self, url: str) -> Any:
        if "/commits?" in url:
            self.urls.append(url)
            return [{"sha": SHA}]
        if "/git/trees/" in url:
            self.urls.append(url)
            folder = url.split(f"{SHA}:", 1)[1].split("?", 1)[0]
            tree = [
                {"path": path.removeprefix(folder + "/"), "type": "blob",
                 "size": max(600, len(text))}
                for path, text in self.files.items()
                if path.startswith(folder + "/")
            ]
            return {"tree": [*tree, {"path": "sub", "type": "tree"}], "truncated": self.truncated}
        return super().__call__(url)

    def raw(self, url: str) -> str:
        self.urls.append(url)
        return self.files[url.split(f"/{SHA}/", 1)[1]]


def _docs_set(*sources: Source, **extra: Any) -> TextSet:
    return TextSet("test_en", "accepted", "2026-12-01", {"en": extra.pop("target", 1)},
                   sources, files_at="cutoff", drop_duplicates=True, **extra)


def test_docs_are_taken_in_hash_order_at_the_commit_before_the_cutoff() -> None:
    files = {f"docs/page-{i}.md": DOC + f"Page {i}." for i in range(6)}
    files |= {
        "docs/zh.md": "缓存把结果存在磁盘上，满了以后会删掉最旧的一条记录。",
        "docs/long.md": "word " * MAX_CHARS,
        "docs/build.py": "print('not a document')",
        "README.md": DOC,
    }
    github = FakeDocsGitHub([], files)
    source = Source("a/b", "en", ("readme", "docs"), 0, "docs", 4, "README.md")
    records, tally = fetch_set(github, _docs_set(source), lambda _: None, github.raw)
    docs = [r.id.rsplit(":", 1)[1] for r in records if r.kind == "docs"]
    pages = [f"docs/page-{i}.md" for i in range(6)]
    by_hash = sorted(pages, key=lambda p: hashlib.sha256(p.encode("utf-8")).hexdigest())
    assert docs == by_hash[:4]
    assert [r.kind for r in records].count("readme") == 1
    assert not set(tally.skipped.get("a/b", {})) - {"doc_too_long", "doc_language_zh"}
    assert "until=2026-12-01T00%3A00%3A00Z" in github.urls[0]
    assert all(SHA in url for url in github.urls[1:])


def test_a_truncated_docs_listing_is_an_error() -> None:
    github = FakeDocsGitHub([], {"docs/a.md": DOC})
    github.truncated = True
    with pytest.raises(FetchError, match="truncated"):
        fetch_set(github, _docs_set(Source("a/b", "en", ("docs",), 0, "docs", 1)),
                  lambda _: None, github.raw)


def test_a_test_set_keeps_only_a_readme_in_its_own_language() -> None:
    github = FakeDocsGitHub([], {"README.md": DOC})
    text_set = TextSet("test_zh", "accepted", "2026-12-01", {"zh": 1},
                       (Source("a/b", "zh", ("readme",), 0, readme_path="README.md"),),
                       files_at="cutoff")
    records, tally = fetch_set(github, text_set, lambda _: None, github.raw)
    assert records == [] and tally.skipped["a/b"] == {"readme_language_en": 1}


def test_reserves_are_used_in_order_only_while_the_target_is_not_met() -> None:
    github = FakeDocsGitHub([], {"README.md": DOC, "docs/a.md": DOC, "docs/b.md": DOC + "More."})
    first = Source("a/one", "en", ("readme",), 0, readme_path="README.md")
    reserves = (
        Source("a/two", "en", ("readme",), 0, readme_path="README.md"),  # a duplicate text
        Source("a/three", "en", ("docs",), 0, "docs", 5),
        Source("a/four", "en", ("readme",), 0, readme_path="README.md"),
    )
    text_set = _docs_set(first, target=2, reserves=reserves)
    records, tally = fetch_set(github, text_set, lambda _: None, github.raw)
    assert [r.repo for r in records] == ["a/one", "a/three"]
    assert tally.skipped["a/two"] == {"duplicate": 1} and tally.seen["a/four"] == 0
    enough, _ = fetch_set(github, _docs_set(first, reserves=reserves), lambda _: None, github.raw)
    assert [r.repo for r in enough] == ["a/one"]


@pytest.mark.parametrize(
    "extra",
    [
        {"kinds": ["docs"], "max_issues": 0},
        {"kinds": ["docs"], "max_issues": 0, "docs_path": "docs"},
        {"kinds": ["readme"], "max_issues": 0, "max_docs": 3, "docs_path": "docs"},
        {"kinds": ["issue"], "max_issues": 1, "readme_path": "README.md"},
    ],
)
def test_malformed_docs_and_readme_fields_are_refused(extra: dict[str, Any]) -> None:
    with pytest.raises(RegistryError):
        parse_registry(_registry(test_en=[{"repo": "a/b", "language": "en", **extra}]))


def test_a_reserve_counts_as_owned_by_its_set() -> None:
    raw = _registry(dev=[_repo("a/b")], test_en=[_repo("c/d")])
    raw["sets"]["test_en"]["reserves"] = [_repo("A/B")]
    with pytest.raises(RegistryError, match="two sets"):
        parse_registry(raw)


def test_a_broken_fetch_does_not_ask_for_the_same_page_twice(tmp_path: Path) -> None:
    asked: list[str] = []

    def get(url: str) -> Any:
        asked.append(url)
        if url == "bad":
            raise FetchError("broken off")
        return {"url": url, "text": "正文"}

    kept = resumable(get, tmp_path / "answers")
    assert kept("a") == kept("a") == {"url": "a", "text": "正文"}
    for _ in range(2):
        with pytest.raises(FetchError):
            kept("bad")  # an error is never kept as an answer
    assert asked == ["a", "bad", "bad"]


def test_a_read_that_times_out_is_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        def __init__(self, fails: bool) -> None:
            self.fails = fails

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            if self.fails:
                raise TimeoutError("The read operation timed out")
            return b'{"ok": 1}'

    answers = [Response(True), Response(False)]
    monkeypatch.setattr("urllib.request.urlopen", lambda *_, **__: answers.pop(0))
    monkeypatch.setattr("time.sleep", lambda _: None)
    assert make_get_json(None)("https://example.invalid/x") == {"ok": 1}


def test_survey_reads_metadata_only() -> None:
    urls = []

    def get_json(url: str) -> Any:
        urls.append(url)
        if "/git/trees/" in url:
            return {"tree": [{"path": "a.md", "type": "blob", "size": 900}], "truncated": False}
        return {"full_name": "a/b", "archived": False, "fork": False, "has_issues": True,
                "open_issues_count": 7, "pushed_at": "2026-12-11T00:00:00Z",
                "default_branch": "main"}

    rows = survey(get_json, [Source("a/b", "en", ("issue", "docs"), 5, "docs", 5)])
    assert rows[0]["docs_files"] == 1
    assert not [u for u in urls if "issues" in u or "readme" in u or "raw." in u]


def test_the_p4_test_sets_can_reach_the_sizes_the_gates_need() -> None:
    """PROJECT_SPEC §4.1: at least 2000 English texts from 12 repositories, 500 Chinese."""
    english, chinese = REGISTRY.sets["test_en"], REGISTRY.sets["test_zh"]
    assert english.targets == {"en": 2000} and chinese.targets == {"zh": 500}
    assert len(english.sources) >= 12
    assert {kind for s in english.sources for kind in s.kinds} == {"issue", "readme", "docs"}
    assert {kind for s in chinese.sources for kind in s.kinds} == {"issue", "readme"}
    assert sum(s.max_issues + s.max_docs for s in english.sources) >= 2000
    assert sum(s.max_issues for s in chinese.sources) >= 500
    for text_set in (english, chinese):
        assert text_set.files_at == "cutoff" and text_set.drop_duplicates
        assert {s.language for s in text_set.sources + text_set.reserves} == set(text_set.targets)


def test_real_text_folder_is_ignored_by_git() -> None:
    gitignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8")
    assert "data/real/" in gitignore.splitlines()
