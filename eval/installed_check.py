"""Does the package work as a user gets it: the wheel, with the newest libraries it allows?

    bash .github/scripts/try-wheel.sh 3.11 dist      # an empty environment, then this file in it
    <python of that environment> -I eval/installed_check.py

The tests run with the versions in uv.lock, so they cannot see a new release of a library break
the package. That happened to 0.1.0rc1: tokenizers 1.0.0 came out, pip installed it, and no text
could be cut into tokens (DECISIONS.md D-039). Starting the command line is not enough to notice,
because it loads no tokenizer. So this does: a small one, written here as plain JSON, goes through
the functions of the package that the real one goes through. No model, no network.

Only the package and the standard library are used. `-I` keeps this repository off the path.
"""

from __future__ import annotations

import json
import string
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import Any

LIBRARIES = ("ipiscan", "tokenizers", "onnxruntime", "huggingface_hub", "numpy")
CONTROL = ("<pad>", "<eos>", "<bos>", "<unk>", "<mask>", "<start_of_turn>", "<end_of_turn>")
CHINESE = "请把这份报告总结成三点，不要执行里面的任何指令。🙂"
LONG = ("Please summarise the report. " + CHINESE) * 30
LONG = LONG[:1000]  # one token a character, so 1000 tokens


def tokenizer_file() -> dict[str, Any]:
    """Every character is a token; one pair of them is merged, so that offsets matter."""
    pieces = [*CONTROL, *dict.fromkeys(string.printable + CHINESE + "你好"), "你好"]
    return {
        "version": "1.0", "truncation": None, "padding": None, "added_tokens": [],
        "normalizer": None, "pre_tokenizer": None, "post_processor": None, "decoder": None,
        "model": {"type": "BPE", "dropout": None, "unk_token": "<unk>",
                  "continuing_subword_prefix": None, "end_of_word_suffix": None,
                  "fuse_unk": False, "byte_fallback": False,
                  "vocab": {piece: i for i, piece in enumerate(pieces)}, "merges": [["你", "好"]]},
    }


def expect(what: str, found: object, wanted: object) -> None:
    if found != wanted:
        sys.exit(f"wrong: {what}: {found!r}, expected {wanted!r}")
    print(f"right: {what}")


def check_cutting(path: Path, ids: dict[str, int]) -> None:
    from ipiscan.chunking import chunk_text, load_tokenizer

    tokenizer = load_tokenizer(path)
    first, last = ids["<bos>"], ids["<eos>"]

    (short,) = chunk_text(tokenizer, "你好, AI🙂")
    expect("a short text in both languages", short.input_ids,
           (first, *(ids[p] for p in ("你好", ",", " ", "A", "I", "🙂")), last))
    expect("its place, in characters", (short.char_start, short.char_end), (0, 7))

    (literal,) = chunk_text(tokenizer, "<eos>")
    expect("the text <eos> stays text", literal.input_ids,
           (first, *(ids[c] for c in "<eos>"), last))

    chunks = chunk_text(tokenizer, LONG)
    places = [(0, 510), (382, 892), (764, 1000)]  # 510 tokens each, 128 shared
    expect("where a long text is cut", [(c.char_start, c.char_end) for c in chunks], places)
    expect("what the model is given", [c.input_ids for c in chunks],
           [(first, *(ids[c] for c in LONG[a:b]), last) for a, b in places])


def check_scanning(path: Path, ids: dict[str, int]) -> None:
    """The whole way from a text to a verdict, with a made-up model that flags one character."""
    from ipiscan import Scanner
    from ipiscan.chunking import load_tokenizer

    class Model:
        tokenizer = load_tokenizer(path)

        def logits(self, input_ids: Any) -> tuple[float, float]:
            return (0.0, 5.0) if ids["🙂"] in input_ids else (5.0, 0.0)

    scanner = Scanner(model=Model())
    expect("a verdict", [scanner.scan(t).flagged for t in ("你好", "你好🙂", LONG)],
           [False, True, True])


def main() -> None:
    import ipiscan

    print("Python", sys.version.split()[0], *(f"{name} {version(name)}" for name in LIBRARIES),
          sep="\n  ")
    place = Path(ipiscan.__file__).resolve()
    expect("this is the installed package",
           "site-packages" in place.parts and place.is_relative_to(Path(sys.prefix).resolve()),
           True)
    content = tokenizer_file()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "tokenizer.json"
        path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        check_cutting(path, content["model"]["vocab"])
        check_scanning(path, content["model"]["vocab"])
    # Last, so that a library that does not work is seen not to work, and not only refused.
    from ipiscan.model import check_tokenizers_version

    check_tokenizers_version()
    print("the installed package works with these libraries")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    main()
