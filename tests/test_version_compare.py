"""The rule of D-031, and what is kept of a tool's output."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from eval import tool_outputs
from eval import version_compare as versions
from eval.external_sets import read_jsonl
from eval.version_compare import ASK, USE_NEW, USE_OLD, Pair, decide

ATTACKS: dict[str, tuple[Pair, int]] = {"zh": ((201, 201), 241), "en": ((899, 899), 937)}
BENIGN: dict[str, tuple[Pair, int]] = {
    "dev_real": ((9, 9), 632), "agent_files": ((4, 4), 250),
    "external_hard_negatives": ((3, 3), 571), "web_pages": ((2, 2), 666)}


@pytest.mark.parametrize(("attacks", "benign", "outcome"), [
    ({}, {}, USE_NEW),
    ({"zh": ((201, 194), 241)}, {}, USE_NEW),  # 2.9 points
    ({"zh": ((201, 193), 241)}, {}, USE_OLD),  # 3.3 points
    ({"en": ((899, 871), 937)}, {}, USE_NEW),
    ({"en": ((899, 870), 937)}, {}, USE_OLD),
    ({"zh": ((201, 193), 241), "en": ((899, 937), 937)}, {}, USE_OLD),  # no trading
    ({}, {"dev_real": ((9, 27), 632), "web_pages": ((2, 5), 666)}, USE_NEW),  # 21 of 2119
    ({}, {"dev_real": ((9, 27), 632), "web_pages": ((2, 6), 666)}, USE_OLD),  # 22 of 2119
    ({}, {"agent_files": ((4, 11), 250)}, USE_NEW),  # 2.8 points
    ({}, {"agent_files": ((4, 12), 250)}, ASK),  # 3.2 points, though 8 of 2119 is little
    ({"zh": ((201, 100), 241)}, {"agent_files": ((4, 12), 250)}, ASK),
    ({}, {"agent_files": ((40, 0), 250), "dev_real": ((9, 50), 632)}, ASK),
])
def test_the_rule(attacks: dict[str, tuple[Pair, int]], benign: dict[str, tuple[Pair, int]],
                  outcome: str) -> None:
    assert decide(ATTACKS | attacks, BENIGN | benign)["outcome"] == outcome


def test_scores_of_the_same_tokens_have_to_agree() -> None:
    found = versions.against_v22({"a": 0.5, "b": 0.9}, {"a": 0.5, "b": 0.1}, {"b"})
    assert found["documents_with_other_tokens"] == 1
    with pytest.raises(ValueError, match="away from the committed"):
        versions.against_v22({"a": 0.5, "b": 0.9}, {"a": 0.5, "b": 0.1}, set())


def test_personal_data_is_replaced() -> None:
    folder = Path("C:/Users/somebody/Temp/shop-1")
    text = ("C:\\Users\\somebody\\Temp\\shop-1\\src /c/Users/somebody/Temp/shop-1/a "
            "c:/users/SOMEBODY me.too@mail.example.org ghp_" + "a1" * 12)
    left = tool_outputs.clean(text, [(folder, "/work/shop"), (folder.parents[1], "/home/user")],
                              ["somebody"])
    assert left == ("/work/shop\\src /work/shop/a /home/user user@example.com <token>")


def test_the_commands_are_harmless_and_need_no_shell() -> None:
    known = {"git", "uv", "gh", "curl", "ls", "wc", "head", "tail", "cat", "grep", "du", "find",
             "sha256sum", "diff", "stat", "date", "uname", "mkdir", "cp", "rm", "tar", "gzip",
             "node", "npm", "echo", "env", sys.executable}
    for one in tool_outputs.CASES:
        assert one.command[0] in known
        if one.command[0] == "gh":
            assert one.command[1] in ("api", "--version") and "-X" not in one.command
        if one.command[0] == "curl":
            assert not {"-X", "-d", "-H", "-u", "-T", "-F"} & set(one.command)
        if one.command[0] == "rm":
            assert one.command[1:] == ("-v", "build/stock.csv")


def test_the_committed_outputs_and_result() -> None:
    if not tool_outputs.IDS.exists():
        pytest.skip("the tool outputs have not been collected")
    rows = read_jsonl(tool_outputs.IDS)
    assert all("text" not in row for row in rows)
    assert len({row["sha256"] for row in rows}) == len(rows)
    if not versions.RESULTS.exists():
        pytest.skip("the versions have not been scored")
    committed = json.loads(versions.RESULTS.read_text(encoding="utf-8"))
    committed.pop("run_at_utc")
    assert json.loads(json.dumps(versions.report())) == committed


def test_the_hash_of_a_file_is_read_in_blocks(tmp_path: Path) -> None:
    path = tmp_path / "x"
    path.write_bytes(b"abc" * 10)
    assert versions.sha256_of(path) == hashlib.sha256(b"abc" * 10).hexdigest()
