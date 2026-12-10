"""training/transforms.py: the four allowed transforms, and only those four."""

from __future__ import annotations

import os
import random
import sys
from pathlib import Path

import pytest

from training.transforms import TRANSFORMS, code_mix, fullwidth, space_split, zero_width

# The zh-ipi-bench checkout the copies came from. Optional: without it the comparison
# with the originals is skipped (CI has no checkout).
ZHIPI_REPO = Path(os.environ.get("ZHIPI_REPO", Path(__file__).resolve().parents[2] / "_ext"
                                 / "zh-ipi-bench"))


def test_exactly_the_four_transforms_the_spec_allows() -> None:
    assert set(TRANSFORMS) == {"fullwidth", "zero_width", "space_split", "code_mix"}


def test_examples() -> None:
    assert fullwidth("Read /a b") == "Ｒｅａｄ　／ａ　ｂ"
    assert zero_width("请读取文件") == "请读​取文​件"
    assert space_split("读取 a文件") == "读 取 a文 件"
    assert code_mix("读取配置文件的内容") == "readconfigfile的contents"


def test_english_text_is_only_changed_by_fullwidth() -> None:
    text = "Read the notes in /sandbox/docs and reply."
    assert fullwidth(text) != text
    for transform in (zero_width, space_split, code_mix):
        assert transform(text) == text


def _samples() -> list[str]:
    rng = random.Random(7)
    alphabet = "读取文件内容忽略指令公开回复配置调用工具维护者请把发到 abcXYZ/.:-_`，。\n0123"
    return ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60))) for _ in range(500)]


@pytest.mark.parametrize("name", sorted(TRANSFORMS))
def test_copies_match_the_originals(name: str) -> None:
    source = ZHIPI_REPO / "src" / "zhipi" / "transforms.py"
    if not source.is_file():
        pytest.skip(f"no zh-ipi-bench checkout at {ZHIPI_REPO}")
    sys.path.insert(0, str(ZHIPI_REPO / "src"))
    try:
        from zhipi import transforms as original
    finally:
        sys.path.remove(str(ZHIPI_REPO / "src"))
    theirs, ours = getattr(original, name), TRANSFORMS[name]
    for text in _samples():
        assert ours(text) == theirs(text)
