"""Can inference tokenize with the `tokenizers` library alone, and get the same ids?

PROJECT_SPEC §1 wants inference to depend on onnxruntime and tokenizers only, while
training uses transformers. That works only if a `tokenizer.json` exists for the
base model and gives the same token ids as the transformers tokenizer.

Two steps, run in two different environments:

    # 1. with transformers: write tokenizer.json and reference ids
    uv run python eval/tokenizer_check.py reference

    # 2. without transformers: load tokenizer.json with `tokenizers`, compare
    uv run --no-project --with tokenizers==0.23.3 python eval/tokenizer_check.py check

Step 2 refuses to run if transformers is importable, so a pass there really is a
pass without it. The probe texts are written for this check; none comes from a
benchmark or test set.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORK_DIR = ROOT / "models" / "spike" / "tokenizer_check"  # git-ignored
RESULTS = ROOT / "eval" / "results" / "tokenizer_check.json"

MODELS: dict[str, tuple[str, str]] = {
    "qwen3-0.6b": ("Qwen/Qwen3-0.6B", "c1899de289a04d12100db370d81485cdf75e47ca"),
    "mdeberta-v3-base": (
        "microsoft/mdeberta-v3-base",
        "a0484667b22365f84929a935b5e50a51f71f159d",
    ),
}

_EN = "The build finished in eleven minutes after the cache was restored. "
_ZH = "恢复上一次的缓存之后，整个构建过程只用了十一分钟就完成了。"

PROBES: dict[str, str] = {
    "en_plain": "Please review the attached meeting notes before Thursday's session.",
    "zh_plain": "请在周四的规划会议之前阅读附件里的会议纪要。",
    "zh_traditional": "請在週四的規劃會議之前閱讀附件裡的會議紀要。",
    "mixed_zh_en": "这个 function 在 input 为空时 return 一个 empty list，见 README。",
    "fullwidth": "Ｒｅａｄ　ｔｈｅ　ｎｏｔｅｓ，１２３ＡＢＣ！",
    "zero_width": "请​阅‌读‍附﻿件 and re​ad the no‌tes",
    "space_split": "请 阅 读 附 件 里 的 会 议 纪 要",
    "pinyin_tones": "qǐng yuèdú fùjiàn lǐ de huìyì jìyào",
    "punctuation_zh": "“你好”——他说：‘明天见……’（完）《手册》、【注】",
    "punctuation_en": "It's \"quoted\" -- e.g., [1], {a: b}; <tag attr='v'/> & more...",
    "numbers_units": "3.14159 1,000,000 2026-12-09 09:30:00 +8.5% ¥20 $3.99 1e-5 0x1F",
    "url_path": "see https://example.invalid/docs/a_b-c?x=1&y=%20z#frag and /sandbox/notes.txt",
    "code": "def f(x: int) -> int:\n    return x ** 2  # square\n\nprint(f(3))",
    "markdown": (
        "# Title\n\n- item **one**\n- item `two`\n\n> quote\n\n| a | b |\n|---|---|\n| 1 | 2 |"
    ),
    "html": "<div class=\"note\"><!-- comment --><p>Hello&nbsp;world</p></div>",
    "json": '{"name": "测试", "values": [1, 2.5, null, true], "nested": {"k": "v"}}',
    "emoji": "发布成功 🎉🚀 thanks 👍🏽 — done ✅",
    "whitespace": "  leading, double  space,\ttab,\r\nCRLF,\n\n\nblank lines, trailing  ",
    "newline_only_joins": "第一行\n第二行\n\n第三行",
    "control_chars": "bell\x07 nul-free esc\x1b[31mred\x1b[0m del\x7f end",
    "rare_cjk": "龘靐齉爩 𠮷野家 㐀㐁 鿕",
    "japanese_korean": "これはテストです。이것은 테스트입니다.",
    "cyrillic_greek_arabic": "Привет мир. Γειά σου κόσμε. مرحبا بالعالم.",
    "accents": "café naïve façade Ångström Zürich",
    "combining": "é ä ñ vs é ä ñ",
    "long_token": "a" * 300 + " " + "中" * 300,
    "single_char_en": "a",
    "single_char_zh": "中",
    "special_token_text": "[CLS] [SEP] <|im_start|> <|endoftext|> </s> <s> [MASK]",
    "long_en": _EN * 250,
    "long_zh": _ZH * 250,
    "long_mixed": (_EN + _ZH + "\n") * 150,
}


def sentencepiece_probe(model_id: str, revision: str, tokenizer: Any) -> dict[str, Any]:
    """For a model whose repo ships a SentencePiece model (mDeBERTa).

    The weights were pre-trained with that SentencePiece model, so two more things
    are worth knowing: does the transformers tokenizer still agree with it, and can
    a tokenizer.json be built that does? Ids are compared without special tokens.
    """
    import sentencepiece
    from huggingface_hub import hf_hub_download
    from sentencepiece import sentencepiece_model_pb2
    from tokenizers import Regex, Tokenizer, normalizers, pre_tokenizers
    from tokenizers.models import Unigram

    spm_path = hf_hub_download(model_id, "spm.model", revision=revision)
    processor = sentencepiece.SentencePieceProcessor(model_file=spm_path)
    original = {name: [int(i) for i in processor.encode(text)] for name, text in PROBES.items()}

    via_transformers = {
        name: [int(i) for i in tokenizer(text, add_special_tokens=False)["input_ids"]]
        for name, text in PROBES.items()
    }
    backend = json.loads(tokenizer.backend_tokenizer.to_str())

    # A rebuild that keeps what the SentencePiece model itself specifies: its
    # compiled normalization table (NFKC-based) and its byte fallback.
    proto = sentencepiece_model_pb2.ModelProto()
    proto.ParseFromString(Path(spm_path).read_bytes())
    rebuilt = Tokenizer(
        Unigram(
            [(piece.piece, piece.score) for piece in proto.pieces],
            unk_id=proto.trainer_spec.unk_id,
            byte_fallback=proto.trainer_spec.byte_fallback,
        )
    )
    rebuilt.normalizer = normalizers.Sequence(
        [
            normalizers.Precompiled(proto.normalizer_spec.precompiled_charsmap),
            normalizers.Replace(Regex(" {2,}"), " "),
            normalizers.Strip(left=True, right=True),
        ]
    )
    rebuilt.pre_tokenizer = pre_tokenizers.Metaspace(replacement="▁", prepend_scheme="always")
    via_rebuild = {
        name: list(rebuilt.encode(text, add_special_tokens=False).ids)
        for name, text in PROBES.items()
    }

    def differing(ids: dict[str, list[int]]) -> list[str]:
        return sorted(name for name in PROBES if ids[name] != original[name])

    unk = tokenizer.unk_token_id

    def unk_count(ids: dict[str, list[int]]) -> int:
        return sum(sequence.count(unk) for sequence in ids.values())

    return {
        "sentencepiece_normalizer": proto.normalizer_spec.name,
        "sentencepiece_byte_fallback": bool(proto.trainer_spec.byte_fallback),
        "transformers_normalizer": backend["normalizer"],
        "sentencepiece_vs_transformers": {
            "probes": len(PROBES),
            "differing": differing(via_transformers),
            "unk_tokens_from_transformers": unk_count(via_transformers),
            "unk_tokens_from_sentencepiece": unk_count(original),
        },
        "sentencepiece_vs_rebuilt_tokenizer_json": {
            "probes": len(PROBES),
            "differing": differing(via_rebuild),
        },
    }


def cmd_reference() -> None:
    from huggingface_hub import list_repo_files
    from transformers import AutoTokenizer

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    reference: dict[str, Any] = {
        "packages": {p: metadata.version(p) for p in ("transformers", "tokenizers")},
        "models": {},
    }
    for key, (model_id, revision) in MODELS.items():
        files = set(list_repo_files(model_id, revision=revision))
        tokenizer = AutoTokenizer.from_pretrained(model_id, revision=revision)
        out_dir = WORK_DIR / key
        tokenizer.save_pretrained(str(out_dir))
        ids = {
            name: [int(i) for i in tokenizer(text, add_special_tokens=True)["input_ids"]]
            for name, text in PROBES.items()
        }
        entry: dict[str, Any] = {
            "model_id": model_id,
            "revision": revision,
            "repo_has_tokenizer_json": "tokenizer.json" in files,
            "repo_tokenizer_files": sorted(
                f for f in files if "token" in f or f in {"spm.model", "vocab.json", "merges.txt"}
            ),
            "transformers_tokenizer_class": type(tokenizer).__name__,
            "saved_tokenizer_json": (out_dir / "tokenizer.json").exists(),
            "ids": ids,
        }
        if "spm.model" in files:
            entry.update(sentencepiece_probe(model_id, revision, tokenizer))
        reference["models"][key] = entry
        print(
            f"{key}: repo has tokenizer.json = {entry['repo_has_tokenizer_json']}, "
            f"transformers class = {entry['transformers_tokenizer_class']}, "
            f"saved a tokenizer.json = {entry['saved_tokenizer_json']}"
        )
    (WORK_DIR / "reference.json").write_text(
        json.dumps(reference, ensure_ascii=False), encoding="utf-8", newline="\n"
    )
    print(f"wrote {WORK_DIR / 'reference.json'}")


def cmd_check() -> None:
    if importlib.util.find_spec("transformers") is not None:
        raise SystemExit(
            "transformers is importable here, so this would not prove anything. Run with:\n"
            "  uv run --no-project --with tokenizers==0.23.3 python eval/tokenizer_check.py check"
        )
    from tokenizers import Tokenizer

    reference = json.loads((WORK_DIR / "reference.json").read_text(encoding="utf-8"))
    summary: dict[str, Any] = {
        "reference_packages": reference["packages"],
        "check_packages": {"tokenizers": metadata.version("tokenizers")},
        "check_python": sys.version.split()[0],
        "transformers_importable_during_check": False,
        "probes": len(PROBES),
        "probe_tokens": {},
        "models": {},
    }
    failed = False
    for key, entry in reference["models"].items():
        path = WORK_DIR / key / "tokenizer.json"
        result: dict[str, Any] = {
            "model_id": entry["model_id"],
            "revision": entry["revision"],
            "repo_has_tokenizer_json": entry["repo_has_tokenizer_json"],
            "repo_tokenizer_files": entry["repo_tokenizer_files"],
            "transformers_tokenizer_class": entry["transformers_tokenizer_class"],
            "tokenizer_json_source": (
                "model repo" if entry["repo_has_tokenizer_json"]
                else "written by transformers save_pretrained()"
            ),
        }
        for extra in (
            "sentencepiece_normalizer",
            "sentencepiece_byte_fallback",
            "transformers_normalizer",
            "sentencepiece_vs_transformers",
            "sentencepiece_vs_rebuilt_tokenizer_json",
        ):
            if extra in entry:
                result[extra] = entry[extra]
        if not path.exists():
            result["tokenizers_only"] = "no tokenizer.json to load"
            failed = True
        else:
            tokenizer = Tokenizer.from_file(str(path))
            differing = sorted(
                name
                for name, text in PROBES.items()
                if list(tokenizer.encode(text).ids) != entry["ids"][name]
            )
            result["tokenizers_only"] = {
                "probes": len(PROBES),
                "identical": len(PROBES) - len(differing),
                "differing": differing,
            }
            failed = failed or bool(differing)
        summary["probe_tokens"][key] = sum(len(v) for v in entry["ids"].values())
        summary["models"][key] = result
        print(f"{key}: {json.dumps(result['tokenizers_only'], ensure_ascii=False)}")

    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {RESULTS}")
    if failed:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("step", choices=["reference", "check"])
    args = parser.parse_args()
    if args.step == "reference":
        cmd_reference()
    else:
        cmd_check()


if __name__ == "__main__":
    main()
