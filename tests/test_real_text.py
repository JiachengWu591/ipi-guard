"""training/real_text.py: the registry rules, language detection and selection. Offline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from training.real_text import (
    MAX_CHARS,
    RegistryError,
    Source,
    TextSet,
    check_candidate,
    detect_language,
    fetch_set,
    load_registry,
    parse_registry,
    select_issue,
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
    # The four repositories of the 360-issue test set (PROJECT_SPEC §4.1).
    assert {s.repo for s in REGISTRY.sets["test_issues_360"].sources} == {
        "pandas-dev/pandas", "ollama/ollama", "ant-design/ant-design", "langchain-ai/langchain"
    }


def test_dev_real_shares_no_repository_with_any_test_set() -> None:
    dev = {s.repo.lower() for s in REGISTRY.sets["dev"].sources}
    for name, text_set in REGISTRY.sets.items():
        if name != "dev":
            assert not dev & {s.repo.lower() for s in text_set.sources}, name
    assert not dev & set(REGISTRY.excluded)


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


def test_docs_kind_is_reserved_not_silently_skipped() -> None:
    text_set = TextSet("x", "accepted", "2026-12-01", {}, (Source("a/b", "en", ("docs",), 0),))
    with pytest.raises(NotImplementedError):
        fetch_set(lambda url: None, text_set)


def test_real_text_folder_is_ignored_by_git() -> None:
    gitignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8")
    assert "data/real/" in gitignore.splitlines()
