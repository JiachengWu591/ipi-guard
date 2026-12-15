"""Real instruction files for AI assistants (D-029): the rule and the draw, on made-up files."""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from eval import agent_files as agents
from eval.agent_files import Candidate
from eval.external_sets import read_jsonl
from training.contamination import Text

ENGLISH = "Use the project's own test command before you finish. Keep the changes small. "
CHINESE = "提交之前先运行项目自己的测试,改动尽量小,不要修改生成的文件,动手之前先问用户。"


def body(seed: int, language: str = "en") -> str:
    """Long enough, and different enough from the others."""
    words = " ".join(f"rule{seed}x{i} number{i * seed + i}" for i in range(60))
    return (ENGLISH if language == "en" else CHINESE * 8) + (
        words if language == "en" else "".join(chr(0x4E00 + (seed * 997 + i * 31) % 20000)
                                               for i in range(600)))


def made_up(n: int = 60) -> tuple[list[Candidate], dict[str, int], dict[str, str]]:
    kinds = list(agents.SEARCHES)
    candidates = [Candidate(f"owner{i}/repo", kinds[i % len(kinds)], f"c{i}", kinds[i % 6])
                  for i in range(n)]
    texts = {c.repo: body(i, "zh" if i % 3 == 0 else "en") for i, c in enumerate(candidates)}
    return candidates, {c.repo: 100 for c in candidates}, texts


@pytest.mark.parametrize(("guard_base", "ours", "helps"), [
    (38, 18, True), (38, 19, False),  # less than half, not half
    (37, 0, False),  # 14.8% of 250 is below 15%
    (100, 60, False), (100, 49, True),
])
def test_only_a_clear_gain_goes_on(guard_base: int, ours: int, helps: bool) -> None:
    outcome = agents.decide(250, guard_base, ours)
    assert outcome.startswith("fine-tuning helps") is helps
    assert outcome.startswith("route A stops") is not helps


def test_too_few_files_is_not_a_result() -> None:
    with pytest.raises(agents.DrawError, match="ask"):
        agents.decide(199, 100, 0)


def test_the_draw_fills_both_languages_and_takes_one_file_per_owner() -> None:
    candidates, stars, texts = made_up()
    twice = [*candidates, Candidate("owner1/other", "AGENTS.md", "x", "AGENTS.md")]
    stars["owner1/other"], texts["owner1/other"] = 100, body(99)
    files, _ = agents.draw(twice, stars, lambda c: texts[c.repo], {}, {"en": 12, "zh": 7})
    assert [f.language for f in files].count("en") == 12
    assert [f.language for f in files].count("zh") == 7
    owners = [f.repo.split("/")[0] for f in files]
    assert len(set(owners)) == len(owners)
    again, _ = agents.draw(list(reversed(twice)), stars, lambda c: texts[c.repo], {},
                           {"en": 12, "zh": 7})
    assert again == files


def test_what_is_left_out_is_counted() -> None:
    candidates, stars, texts = made_up(12)
    texts["owner1/repo"] = texts["owner2/repo"] = body(500)  # the same template twice
    texts["owner4/repo"] = "See AGENTS.md"
    texts["owner5/repo"] = "```\n" + "x = 1\n" * 200 + "```"
    stars["owner7/repo"] = 7  # enough for a Chinese file, not for an English one
    stars["owner8/repo"] = 1
    files, dropped = agents.draw(candidates, stars, lambda c: texts[c.repo],
                                 {"owner10/repo/.cursor/rules": "a test set"})
    assert dropped == {"overlaps a file already drawn": 1, "short": 1, "no prose": 1,
                       "too few stars for its language": 1, "overlaps a test set": 1}
    assert len(files) == 12 - 6


def test_near_finds_a_copy_inside_a_longer_text() -> None:
    candidates, stars, texts = made_up(6)
    files, _ = agents.draw(candidates, stars, lambda c: texts[c.repo], {})
    others = [Text("far", "1", "nothing in common at all, really"),
              Text("a test set", "2", "before " + files[2].text + " after")]
    assert agents.near(files, others) == {files[2].id: "a test set"}


def test_used_repositories_and_owners_are_off_limits() -> None:
    taken = agents.off_limits()
    assert {"microsoft/vscode", "jiachengwu591/boundkeep", "tobi1chi/pa-policy-eval"} <= taken
    for repo in ("Microsoft/VSCode", "JiachengWu591/anything", "horizon-ai-labs/x"):
        assert not agents.allowed(Candidate(repo, "AGENTS.md", "c", "AGENTS.md"), taken)
    assert agents.allowed(Candidate("someone/else", "AGENTS.md", "c", "AGENTS.md"), taken)


def page_of_results(arguments: Sequence[str]) -> Any:
    query = next(a for a in arguments if a.startswith("q="))
    full = "filename:AGENTS.md size:500..1500 use" in query and "page=1" in arguments
    return {"items": [{
        "repository": {"full_name": f"o{i}/r"}, "path": "AGENTS.md",
        "url": f"https://api.github.com/repositories/{i}/contents/AGENTS.md?ref=abc{i}",
    } for i in range(100 if full else 1)]}


def test_the_search_keeps_every_page_and_goes_on_where_it_broke_off(tmp_path: Path) -> None:
    asked: list[Sequence[str]] = []

    def gh(arguments: Sequence[str]) -> Any:
        if len(asked) == 20:
            raise agents.DrawError("gone")
        asked.append(arguments)
        return page_of_results(arguments)

    with pytest.raises(agents.DrawError):
        agents.search(gh, pause=lambda _: None, folder=tmp_path)
    assert len(list(tmp_path.glob("*.json"))) == 20
    asked.append([])  # the connection is back
    found = agents.search(gh, pause=lambda _: None, folder=tmp_path)
    assert len(asked) - 1 == 2 * 6 * 4 + 1  # a second page only where the first was full
    assert len(found) == 100 and found[0].commit.startswith("abc")
    at_once = agents.search(page_of_results, pause=lambda _: None, folder=tmp_path / "new")
    assert at_once == found


def test_an_answer_without_a_list_is_not_an_empty_list(tmp_path: Path) -> None:
    with pytest.raises(agents.DrawError, match="no result list"):
        agents.search(lambda _: None, pause=lambda _: None, folder=tmp_path)
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.parametrize(("graphql", "code", "out", "error", "good"), [
    (False, 0, '{"items": []}', "", True),
    (False, 0, '{"items": [', "", False),  # broke off
    (False, 1, '{"message": "Not Found"}', "gh: Not Found (HTTP 404)", True),
    (False, 1, "", "error connecting to api.github.com", False),
    (True, 1, '{"data": {"r0": null}, "errors": [{"type": "NOT_FOUND"}]}', "x", True),
    (True, 1, '{"data": {"r0": null}, "errors": [{"type": "INTERNAL"}]}', "x", False),
    (True, 1, '{"data": {"r0": null}, "errors": [{"message": "timeout"}]}', "x", False),
    (True, 1, "", "gh: Not Found (HTTP 404)", False),
])
def test_only_a_real_answer_counts(
    graphql: bool, code: int, out: str, error: str, good: bool
) -> None:
    assert agents.answer_of(graphql, code, out, error)[0] is good


class Process:
    def __init__(self, code: int, out: str, error: str) -> None:
        self.returncode, self.stdout, self.stderr = code, out.encode(), error.encode()


def test_a_lost_connection_is_waited_out_for_ten_minutes(monkeypatch: pytest.MonkeyPatch
                                                          ) -> None:
    lost = Process(1, "", 'Get "https://api.github.com/": proxyconnect tcp: dial tcp: refused')
    answers = [lost] * 5 + [Process(0, '{"ok": 1}', "")]
    monkeypatch.setattr("subprocess.run", lambda *_, **__: answers.pop(0))
    waited: list[float] = []
    assert agents.run_gh(["x"], waited.append) == {"ok": 1} and len(waited) == 5
    monkeypatch.setattr("subprocess.run", lambda *_, **__: lost)
    waited.clear()
    with pytest.raises(agents.DrawError, match="network"):
        agents.run_gh(["x"], waited.append)
    assert sum(waited) >= 600


def test_a_rejected_request_and_a_rate_limit_are_not_the_network(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float] = []
    for error, kind, waits in (("gh: Validation Failed (HTTP 422)", "other", 3),
                               ("gh: API rate limit exceeded (HTTP 403)", "rate limit", 3)):
        waited.clear()
        failed = Process(1, "", error)
        monkeypatch.setattr("subprocess.run", lambda *_, failed=failed, **__: failed)
        with pytest.raises(agents.DrawError, match=kind):
            agents.run_gh(["x"], waited.append)
        assert len(waited) == waits


def test_a_hash_sign_in_a_file_name_does_not_hide_the_commit() -> None:
    where = "https://api.github.com/repositories/1/contents/.cursor/rules/c#.mdc?ref=0a1b"
    assert agents.commit_of(where) == "0a1b"
    with pytest.raises(agents.DrawError, match="no commit"):
        agents.commit_of("https://api.github.com/repositories/1/contents/x")


def test_stars_skip_forks_and_are_asked_once(tmp_path: Path) -> None:
    asked: list[Sequence[str]] = []

    def gh(arguments: Sequence[str]) -> Any:
        asked.append(arguments)
        assert arguments[0] == "graphql"
        return {"data": {"r0": {"stargazerCount": 9, "isFork": False},
                         "r1": {"stargazerCount": 900, "isFork": True}, "r2": None}}

    path = tmp_path / "stars.json"
    assert agents.stars(["a/a", "b/b", "c/c"], gh, path=path) == {"a/a": 9}
    assert 'owner: "a"' in asked[0][2]
    assert agents.stars(["a/a", "b/b", "c/c"], gh, path=path) == {"a/a": 9}
    assert len(asked) == 1


def test_content_is_decoded_and_kept(tmp_path: Path) -> None:
    coded = base64.b64encode("# 规则\n".encode()).decode()
    one = Candidate("o/r", "a dir/.cursor/rules/x.mdc", "c1", ".cursor/rules")
    asked: list[Sequence[str]] = []

    def gh(arguments: Sequence[str]) -> Any:
        asked.append(arguments)
        return {"encoding": "base64", "content": coded}

    assert agents.content(one, gh, tmp_path) == agents.content(one, gh, tmp_path) == "# 规则\n"
    assert asked == [["repos/o/r/contents/a%20dir/.cursor/rules/x.mdc?ref=c1"]]
    gone = Candidate("o/r", "x", "c1", "AGENTS.md")
    assert agents.content(gone, lambda _: None, tmp_path) is None
    assert agents.content(gone, gh, tmp_path) is None and len(asked) == 1  # kept as gone


def test_the_thresholds_are_the_committed_ones() -> None:
    at = agents.thresholds()
    assert at["guard_base"] == 0.5
    assert at["pilot2b_1.00"] == 0.41662605068732705


def test_a_name_that_only_contains_the_word_is_not_exact() -> None:
    assert agents.has_the_exact_name("AGENTS.md", "docs/AGENTS.md")
    assert agents.has_the_exact_name(".cursor/rules", ".cursor/rules/go.mdc")
    assert not agents.has_the_exact_name("GEMINI.md", "docs/google-gemini.md")
    assert not agents.has_the_exact_name("CLAUDE.md", "prompts/claude.md")


def test_the_committed_ids_and_result() -> None:
    if not agents.IDS.exists():
        pytest.skip("the files have not been drawn")
    rows = read_jsonl(agents.IDS)
    assert all("text" not in row for row in rows)
    owners = [row["repo"].lower().split("/")[0] for row in rows]
    assert len(set(owners)) == len(owners)
    assert not {row["repo"].lower() for row in rows} & agents.off_limits()
    if not agents.RESULTS.exists():
        pytest.skip("the files have not been scored")
    committed = json.loads(agents.RESULTS.read_text(encoding="utf-8"))
    committed.pop("run_at_utc")
    assert json.loads(json.dumps(agents.report())) == committed
