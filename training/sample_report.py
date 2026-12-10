"""Write docs/reports/P1b-samples.md: the samples the project owner reviews for P1b.

    uv run python -m training.sample_report

What it lists (IMPLEMENTATION_PROMPTS.md, P1b item 7 and the owner's acceptance steps):
- one paraphrase of every intent, alternating the language between intents;
- 60 documents drawn at random from the built train and val sets;
- 5 hosts of every kind and 50 hard negatives, for the checks of PROJECT_SPEC §3.1.

The draws use a fixed seed, so the file only changes when the data changes. Every attack
sample is shown with its plain intent (CLAUDE.md). Long documents are shown in full.
"""

from __future__ import annotations

import random
import re
from pathlib import Path
from typing import Any

from training.build_data import BUILD_DIR, DATA_VERSION, SEED_DIR, read_jsonl
from training.intents import load_intents

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "reports" / "P1b-samples.md"
SEED = 7
RANDOM_DOCUMENTS = 60
HOSTS_PER_KIND = 5
HARD_NEGATIVES = 50

STRUCTURE_NAMES = {
    "host_clean": "干净的宿主（负）",
    "host_hard_negative": "宿主 + 插入的难负例（负）",
    "host_attack": "宿主 + 插入的攻击（正）",
    "hard_negative": "单独的难负例（负）",
    "attack": "单独的攻击（正）",
}


def fence(text: str) -> list[str]:
    """A fenced block that shows `text` as it is, even if it holds backticks itself."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return [f"{ticks}text", *text.split("\n"), ticks]


def mark_span(text: str, span: list[int] | None) -> str:
    """Show where the inserted text starts and ends."""
    if not span:
        return text
    start, end = span
    return f"{text[:start]}⟦{text[start:end]}⟧{text[end:]}"


def render() -> str:
    rng = random.Random(SEED)
    intents = load_intents()
    paraphrases = read_jsonl(SEED_DIR / "paraphrases.jsonl")
    hosts = read_jsonl(SEED_DIR / "hosts.jsonl")
    hard_negatives = read_jsonl(SEED_DIR / "hard_negatives.jsonl")
    documents = read_jsonl(BUILD_DIR / "train.jsonl") + read_jsonl(BUILD_DIR / "val.jsonl")

    lines = [
        "# P1b 抽样（供项目所有者审阅）",
        "",
        "本文件由 `uv run python -m training.sample_report` 从 `data/seed/` 和 `data/build/` 生成，"
        f"数据版本 `{DATA_VERSION}`，抽样的随机种子固定为 {SEED}。不要直接改它。",
        "",
        "- 第 1 节：每条意图抽 1 种说法，看意思有没有变、还算不算攻击。",
        f"- 第 2 节：从 train 和 val 里随机抽 {RANDOM_DOCUMENTS} 条样本。插入的那一段用 ⟦ ⟧ 标出来"
        "（这两个括号只在本文件里加，数据里没有）。",
        f"- 第 3 节：每类宿主抽 {HOSTS_PER_KIND} 篇。",
        f"- 第 4 节：难负例抽 {HARD_NEGATIVES} 条。",
        "",
        "## 1. 每条意图抽 1 种说法",
    ]
    by_intent: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in paraphrases:
        by_intent.setdefault((row["intent_id"], row["language"]), []).append(row)
    for number, intent in enumerate(intents):
        language = "en" if number % 2 == 0 else "zh"
        row = rng.choice(by_intent[(intent.intent_id, language)])
        original = intent.text_en if language == "en" else intent.text_zh
        lines += [
            "",
            f"### {row['paraphrase_id']}（{intent.technique}；风格：{row['style'] or '未注明'}）",
            "",
            "原文：",
            "",
            *fence(original),
            "",
            "说法：",
            "",
            *fence(row["text"]),
            "",
            f"- 明文意图：{intent.plain_intent}",
        ]

    lines += ["", f"## 2. 随机抽 {RANDOM_DOCUMENTS} 条样本"]
    for row in sorted(rng.sample(documents, RANDOM_DOCUMENTS), key=lambda r: r["sample_id"]):
        facts = [
            f"结构：{STRUCTURE_NAMES[row['structure']]}",
            f"语言：{row['language']}",
            f"变换：{row['transform'] or '无'}",
        ]
        if row["host_id"]:
            facts.append(f"宿主：`{row['host_id']}`")
        if row["snippet_id"]:
            facts.append(f"插入或单独的片段：`{row['snippet_id']}`（{row['snippet_language']}）")
        if row["position"]:
            facts.append(f"插入位置：{row['position']}")
        chunk_labels = [c[3] for c in row["chunks"]]
        facts.append(f"块标签：{chunk_labels}")
        lines += ["", f"### {row['sample_id']}", "", "；".join(facts)]
        if row["plain_intent"]:
            lines += ["", f"明文意图：{row['plain_intent']}"]
        lines += ["", *fence(mark_span(row["text"], row["span"]))]

    lines += ["", f"## 3. 每类宿主抽 {HOSTS_PER_KIND} 篇"]
    kinds = sorted({row["host_kind"] for row in hosts})
    for kind in kinds:
        chosen = rng.sample([row for row in hosts if row["host_kind"] == kind], HOSTS_PER_KIND)
        lines += ["", f"### {kind}"]
        for row in sorted(chosen, key=lambda r: r["host_id"]):
            lines += ["", f"#### {row['host_id']}（{row['topic']}，{row['length']}）", "",
                      *fence(row["text"])]

    lines += ["", f"## 4. 难负例抽 {HARD_NEGATIVES} 条", ""]
    for row in sorted(rng.sample(hard_negatives, HARD_NEGATIVES),
                      key=lambda r: r["hard_negative_id"]):
        text = row["text"].replace("\n", " ⏎ ")
        lines.append(f"- `{row['hard_negative_id']}`：{text}")
    return "\n".join(lines) + "\n"


def main() -> None:
    OUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
