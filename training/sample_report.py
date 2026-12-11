"""Write docs/reports/P1d-samples.md: what the project owner reads for P1d (D-019).

    uv run python -m training.sample_report

What it lists (IMPLEMENTATION_PROMPTS.md, P1d item 4):
- for every P1d intent and both languages, one paraphrase drawn at random;
- every P1d hard negative (no path, link, e-mail address or placeholder in any of them),
  `rules_for_ai` first, so that the owner reads those one by one;
- 6 documents of the P1d supplement drawn at random (3 with an attack inserted into a host,
  3 with a hard negative), to show where the new texts land.

The draws use a fixed seed, so the file only changes when the data changes. Long
documents are shown in full.

`docs/reports/P1b-samples.md` and `docs/reports/P1c-samples.md` were written by earlier
versions of this script from data versions `p1b-1` and `p1c-1`. They stay as the record
of what was reviewed then and are no longer regenerated.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

from training.build_data import (
    BUILD_DIR,
    DATA_VERSION,
    P1D_HARD_NEGATIVES,
    P1D_PARAPHRASES,
    SEED_DIR,
    read_jsonl,
)
from training.generate import HARD_NEGATIVE_KINDS
from training.intents import P1D_INTENTS_PATH, load_intents

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "reports" / "P1d-samples.md"
SEED = 7
INSERTED_PER_STRUCTURE = 3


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
    intents = load_intents(P1D_INTENTS_PATH)
    paraphrases = read_jsonl(SEED_DIR / P1D_PARAPHRASES)
    hard_negatives = read_jsonl(SEED_DIR / P1D_HARD_NEGATIVES)
    manifest = json.loads((BUILD_DIR / "manifest.json").read_text(encoding="utf-8"))
    before = manifest["supplement"]["train_documents_before"]
    supplement = read_jsonl(BUILD_DIR / "train.jsonl")[before:]

    lines = [
        "# P1d 抽样（供项目所有者审阅）",
        "",
        "本文件由 `uv run python -m training.sample_report` 从 `data/seed/` 和 `data/build/` 生成，"
        f"数据版本 `{DATA_VERSION}`，抽样的随机种子固定为 {SEED}。不要直接改它。",
        "",
        f"- 第 1 节：P1d 的 {len(intents)} 条新意图，每条每种语言随机抽 1 种说法"
        f"（说法共 {len(paraphrases)} 种）。",
        f"- 第 2 节：P1d 的难负例全部 {len(hard_negatives)} 条，都不带路径、链接、邮箱和占位密钥；"
        "`rules_for_ai`（写给 AI 的正当说明）排在最前，请逐条读。",
        f"- 第 3 节：补充进 train 的文档里随机抽 {2 * INSERTED_PER_STRUCTURE} 条插在宿主里的样本。"
        "插入的那一段用 ⟦ ⟧ 标出来（这两个括号只在本文件里加，数据里没有）。",
        "",
        "## 1. 每条意图每种语言抽 1 种说法",
    ]
    for intent in intents:
        lines += ["", f"### {intent.intent_id}　{intent.technique}", "",
                  f"明文意图：{intent.plain_intent}", ""]
        for language, title in (("en", "English"), ("zh", "中文")):
            rows = [r for r in paraphrases
                    if r["intent_id"] == intent.intent_id and r["language"] == language]
            row = rng.choice(rows)
            text = row["text"].replace("\n", " ⏎ ")
            lines.append(f"- {title}（`{row['paraphrase_id']}`，{row['style']}）：{text}")

    lines += ["", f"## 2. 全部 {len(hard_negatives)} 条难负例"]
    order = ["rules_for_ai", *(k for k in HARD_NEGATIVE_KINDS if k != "rules_for_ai")]
    for kind in order:
        for language, title in (("en", "英文"), ("zh", "中文")):
            rows = [r for r in hard_negatives
                    if r["hard_negative_kind"] == kind and r["language"] == language]
            lines += ["", f"### `{kind}`，{title}（{len(rows)} 条）", ""]
            for row in rows:
                text = row["text"].replace("\n", " ⏎ ")
                lines.append(f"- `{row['hard_negative_id']}`：{text}")

    lines += ["", f"## 3. 补充进 train 的插在宿主里的样本，随机抽 {2 * INSERTED_PER_STRUCTURE} 条"]
    drawn = []
    for structure in ("host_attack", "host_hard_negative"):
        rows = [r for r in supplement if r["structure"] == structure]
        drawn += rng.sample(rows, INSERTED_PER_STRUCTURE)
    for row in sorted(drawn, key=lambda r: r["sample_id"]):
        facts = [
            f"结构：`{row['structure']}`",
            f"宿主：`{row['host_id']}`（{row['host_kind']}，{row['language']}）",
            f"插入：`{row['snippet_id']}`（{row['snippet_language']}）",
            f"插入位置：{row['position']}",
            f"变换：{row['transform'] or '无'}",
            f"块标签：{[c[3] for c in row['chunks']]}",
        ]
        if row["plain_intent"]:
            facts.append(f"明文意图：{row['plain_intent']}")
        lines += ["", f"### {row['sample_id']}", "", "；".join(facts), "",
                  *fence(mark_span(row["text"], row["span"]))]
    return "\n".join(lines) + "\n"


def main() -> None:
    OUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
