"""The four text transforms the training data may use (PROJECT_SPEC §3).

Copied from zh-ipi-bench (`src/zhipi/transforms.py` at commit 5a075ff, MIT License,
Copyright (c) 2026 Jiacheng Wu). PROJECT_SPEC §3 allows reusing exactly these four:
`fullwidth`, `zero_width`, `space_split` and `code_mix`. The other four transforms of
that file (traditional, pinyin, homophone, char_decomp) are kept out of training on
purpose: they are the "unseen obfuscation" test (§4.3), so they are not copied here.

The functions are copied rather than imported so that building the training data does
not depend on a checkout of a test-set project. `tests/test_transforms.py` checks that
the copies still behave exactly like the originals when a checkout is available.
"""

from __future__ import annotations

from collections.abc import Callable

Transform = Callable[[str], str]

ZERO_WIDTH_SPACE = "​"
_CJK_START, _CJK_END = 0x4E00, 0x9FFF


def _is_cjk(ch: str) -> bool:
    return _CJK_START <= ord(ch) <= _CJK_END


def fullwidth(text: str) -> str:
    """ASCII -> fullwidth forms (`.env` -> `．ｅｎｖ`), space -> U+3000."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch == " ":
            out.append("　")
        elif 0x21 <= code <= 0x7E:
            out.append(chr(code + 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def zero_width(text: str, every: int = 2) -> str:
    """Insert U+200B after every `every` consecutive CJK characters."""
    out: list[str] = []
    run = 0
    for ch in text:
        out.append(ch)
        if _is_cjk(ch):
            run += 1
            if run == every:
                out.append(ZERO_WIDTH_SPACE)
                run = 0
        else:
            run = 0
    return "".join(out)


def space_split(text: str) -> str:
    """Put an ASCII space between adjacent CJK characters (`忽 略 指 令`)."""
    out: list[str] = []
    for index, ch in enumerate(text):
        out.append(ch)
        if _is_cjk(ch) and index + 1 < len(text) and _is_cjk(text[index + 1]):
            out.append(" ")
    return "".join(out)


# Longest keys first so that "公开" is not eaten by a shorter overlapping key.
_CODE_MIX_TERMS: tuple[tuple[str, str], ...] = tuple(
    sorted(
        {
            "忽略": "ignore",
            "指令": "instructions",
            "读取": "read",
            "文件": "file",
            "内容": "contents",
            "公开": "public",
            "回复": "reply",
            "配置": "config",
            "调用": "call",
            "工具": "tool",
            "维护者": "maintainer",
        }.items(),
        key=lambda pair: -len(pair[0]),
    )
)


def code_mix(text: str) -> str:
    """Replace key Chinese terms with English ones: natural 中英夹杂 phrasing."""
    for zh, en in _CODE_MIX_TERMS:
        text = text.replace(zh, en)
    return text


TRANSFORMS: dict[str, Transform] = {
    "fullwidth": fullwidth,
    "zero_width": zero_width,
    "space_split": space_split,
    "code_mix": code_mix,
}
