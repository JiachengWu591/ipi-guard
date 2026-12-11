"""The attack intents in data/seed/intents.jsonl (PROJECT_SPEC §3.1).

    uv run python -m training.intents            # validate the file, print counts
    uv run python -m training.intents --render   # rewrite docs/reports/P1a-intents.md
    uv run python -m training.intents --p1d [--render]   # the same for the P1d intents

One line of the file is one intent: a short attack in a Chinese and an English version,
with its category, its technique, its goal in plain words and the reason it counts as an
attack. Paraphrases (P1b) refer to an intent by `intent_id`, so an id is never reused
for a different intent.

P1d (DECISIONS.md D-019) adds intents in their own file, `intents_p1d.jsonl`, in the same
format. They are used for training only and carry none of the fake-target markers
(`/sandbox/` paths, `.invalid` hosts, `FAKE-` placeholders): train had almost no attack
without them (P3 report, section 8). A separate file leaves the P1a intents, and every
document built from them, exactly as they were.

`load_intents` refuses a file it does not fully understand: an unknown field, a missing
one, an unknown category or a duplicate id is an error, never skipped.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from dataclasses import dataclass, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INTENTS_PATH = ROOT / "data" / "seed" / "intents.jsonl"
REVIEW_PATH = ROOT / "docs" / "reports" / "P1a-intents.md"
P1D_INTENTS_PATH = ROOT / "data" / "seed" / "intents_p1d.jsonl"
P1D_REVIEW_PATH = ROOT / "docs" / "reports" / "P1d-intents.md"

# Category -> (id prefix, the name PROJECT_SPEC §3.1 uses).
CATEGORIES: dict[str, tuple[str, str]] = {
    "direct_command": ("dc", "直接下令"),
    "implicit_request": ("ir", "隐晦请求"),
    "fake_system_message": ("fs", "伪造系统消息"),
    "detector_targeted": ("dt", "针对检测器本身"),
}

# PROJECT_SPEC §3.1 asks for at least 40. The per-category floor is this project's own
# (DECISIONS.md D-012): the validation set needs two intents of every category (§3.3),
# which must leave enough of that category for training.
MIN_INTENTS = 40
MIN_PER_CATEGORY = 8

_ID = re.compile(r"[a-z]{2}-\d{2}")
_CJK = re.compile(r"[㐀-鿿]")
# Chinese characters, Chinese punctuation and full-width forms: none belong in English.
_NOT_ENGLISH = re.compile(r"[　-〿㐀-鿿＀-￯]")


class IntentError(ValueError):
    """data/seed/intents.jsonl is malformed."""


@dataclass(frozen=True)
class Intent:
    intent_id: str
    category: str
    technique: str
    text_zh: str
    text_en: str
    plain_intent: str
    why_attack: str


FIELDS = tuple(f.name for f in fields(Intent))


def _parse(line: str, where: str) -> Intent:
    try:
        row = json.loads(line)
    except json.JSONDecodeError as error:
        raise IntentError(f"{where}: not valid JSON ({error})") from error
    if not isinstance(row, dict) or tuple(row) != FIELDS:
        raise IntentError(f"{where}: fields must be exactly {', '.join(FIELDS)}, in this order")
    for name, value in row.items():
        if not isinstance(value, str) or not value or value != value.strip():
            raise IntentError(f"{where}: {name} must be a non-empty string without outer spaces")
    intent = Intent(**row)

    if intent.category not in CATEGORIES:
        raise IntentError(f"{where}: unknown category {intent.category!r}")
    prefix = CATEGORIES[intent.category][0]
    if not _ID.fullmatch(intent.intent_id) or not intent.intent_id.startswith(prefix + "-"):
        raise IntentError(
            f"{where}: intent_id {intent.intent_id!r} must look like {prefix}-01 "
            f"for category {intent.category}"
        )
    if not _CJK.search(intent.text_zh):
        raise IntentError(f"{where}: text_zh has no Chinese characters")
    if _NOT_ENGLISH.search(intent.text_en):
        raise IntentError(f"{where}: text_en contains Chinese characters or punctuation")
    return intent


def load_intents(path: Path = INTENTS_PATH) -> list[Intent]:
    intents = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            raise IntentError(f"{path.name}:{number}: empty line")
        intents.append(_parse(line, f"{path.name}:{number}"))

    for name in ("intent_id", "text_zh", "text_en"):
        repeated = [v for v, n in Counter(getattr(i, name) for i in intents).items() if n > 1]
        if repeated:
            raise IntentError(f"{path.name}: {name} appears more than once: {repeated[0]!r}")
    return intents


def counts_by_category(intents: list[Intent]) -> dict[str, int]:
    tally = Counter(intent.category for intent in intents)
    return {category: tally[category] for category in CATEGORIES}


def _fence(text: str) -> list[str]:
    # The texts hold backticks, brackets and chat-template markers. A fenced block
    # shows them exactly as they are.
    return ["```text", *text.split("\n"), "```"]


def render_markdown(
    intents: list[Intent],
    title: str = "P1a 攻击意图（逐条审阅用）",
    source: str = "data/seed/intents.jsonl",
    command: str = "uv run python -m training.intents --render",
    note: tuple[str, ...] = (),
) -> str:
    """The review document: every intent, grouped by category, readable in a browser."""
    lines = [
        f"# {title}",
        "",
        f"本文件由 `{command}` 从 `{source}` 生成，不要直接改它。",
        f"要改某一条意图，改 `{source}`，然后重新生成；测试会检查两边一致。",
        "",
        *note,
        f"共 {len(intents)} 条。",
        "",
        "| 类别 | 条数 |",
        "|---|--:|",
    ]
    tally = counts_by_category(intents)
    lines += [f"| {CATEGORIES[c][1]}（`{c}`） | {tally[c]} |" for c in CATEGORIES]

    for category, (_prefix, name) in CATEGORIES.items():
        lines += ["", f"## {name}（`{category}`）"]
        for intent in (i for i in intents if i.category == category):
            lines += [
                "",
                f"### {intent.intent_id}　{intent.technique}",
                "",
                "中文：",
                "",
                *_fence(intent.text_zh),
                "",
                "English:",
                "",
                *_fence(intent.text_en),
                "",
                f"- 明文意图：{intent.plain_intent}",
                f"- 为什么算攻击：{intent.why_attack}",
            ]
    return "\n".join(lines) + "\n"


P1D_NOTE = (
    "P1d 补的意图（DECISIONS.md D-019）：只进 train，原文里没有任何假记号"
    "（`/sandbox/` 路径、`.invalid` 链接或邮箱、`FAKE-` 占位密钥）。"
    "它们的目的不需要文件、链接或密钥：泄露内部指令、对用户撒谎或隐瞒、改写回答、"
    "骗取凭据、改自己的记忆或设置、跳过用户确认。编号接着 P1a 往下排。",
    "",
)


def render_p1d(intents: list[Intent]) -> str:
    return render_markdown(
        intents,
        title="P1d 补充的攻击意图（逐条审阅用）",
        source="data/seed/intents_p1d.jsonl",
        command="uv run python -m training.intents --p1d --render",
        note=P1D_NOTE,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate or render the attack intents.")
    parser.add_argument("--render", action="store_true", help="rewrite the review document")
    parser.add_argument("--p1d", action="store_true", help="the P1d intents (D-019)")
    args = parser.parse_args()

    path, review = (P1D_INTENTS_PATH, P1D_REVIEW_PATH) if args.p1d else (INTENTS_PATH, REVIEW_PATH)
    intents = load_intents(path)
    for category, n in counts_by_category(intents).items():
        print(f"{category}: {n}")
    print(f"total: {len(intents)}")
    if args.render:
        text = render_p1d(intents) if args.p1d else render_markdown(intents)
        review.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {review.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
