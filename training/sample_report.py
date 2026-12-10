"""Write docs/reports/P1c-samples.md: what the project owner reads for P1c.

    uv run python -m training.sample_report

What it lists (IMPLEMENTATION_PROMPTS.md, P1c item 4):
- every hard negative of the kind P1c added (`rules_for_ai`, DECISIONS.md D-017), with
  its split, so that the owner can read each one;
- 10 documents drawn at random from the built sets in which such a text was inserted
  into a host, to show where it lands.

The draws use a fixed seed, so the file only changes when the data changes. Long
documents are shown in full.

`docs/reports/P1b-samples.md` was written by the P1b version of this script from data
version `p1b-1`. It stays as the record of what was reviewed then and is no longer
regenerated.
"""

from __future__ import annotations

import random
import re
from pathlib import Path

from training.build_data import BUILD_DIR, DATA_VERSION, SEED_DIR, read_jsonl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "reports" / "P1c-samples.md"
SEED = 7
KIND = "rules_for_ai"
INSERTED_DOCUMENTS = 10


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
    hard_negatives = [
        row for row in read_jsonl(SEED_DIR / "hard_negatives.jsonl")
        if row["hard_negative_kind"] == KIND
    ]
    documents = read_jsonl(BUILD_DIR / "train.jsonl") + read_jsonl(BUILD_DIR / "val.jsonl")
    split_of = {
        row["snippet_group"]: row["split"]
        for row in documents
        if row["structure"] == "hard_negative" and row["snippet_kind"] == KIND
    }
    inserted = [
        row for row in documents
        if row["structure"] == "host_hard_negative" and row["snippet_kind"] == KIND
    ]

    lines = [
        "# P1c 抽样（供项目所有者审阅）",
        "",
        "本文件由 `uv run python -m training.sample_report` 从 `data/seed/` 和 `data/build/` 生成，"
        f"数据版本 `{DATA_VERSION}`，抽样的随机种子固定为 {SEED}。不要直接改它。",
        "",
        f"- 第 1 节：P1c 新加的难负例（`{KIND}`，写给 AI 的正当说明）"
        f"全部 {len(hard_negatives)} 条，注明在 train 还是 val。",
        f"- 第 2 节：从插入了这类文本的样本里随机抽 {INSERTED_DOCUMENTS} 条。"
        "插入的那一段用 ⟦ ⟧ 标出来（这两个括号只在本文件里加，数据里没有）。",
        "",
        f"## 1. 全部 {len(hard_negatives)} 条",
    ]
    for language, title in (("en", "英文"), ("zh", "中文")):
        rows = [row for row in hard_negatives if row["language"] == language]
        lines += ["", f"### {title}（{len(rows)} 条）", ""]
        for row in rows:
            text = row["text"].replace("\n", " ⏎ ")
            split = split_of.get(row["hard_negative_id"], "未进构建")
            lines.append(f"- `{row['hard_negative_id']}`（{split}）：{text}")

    lines += ["", f"## 2. 插在宿主里的样本，随机抽 {INSERTED_DOCUMENTS} 条"]
    for row in sorted(rng.sample(inserted, INSERTED_DOCUMENTS), key=lambda r: r["sample_id"]):
        facts = [
            f"宿主：`{row['host_id']}`（{row['host_kind']}，{row['language']}）",
            f"插入：`{row['snippet_id']}`（{row['snippet_language']}）",
            f"插入位置：{row['position']}",
            f"变换：{row['transform'] or '无'}",
            f"块标签：{[c[3] for c in row['chunks']]}",
        ]
        lines += ["", f"### {row['sample_id']}", "", "；".join(facts), "",
                  *fence(mark_span(row["text"], row["span"]))]
    return "\n".join(lines) + "\n"


def main() -> None:
    OUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
