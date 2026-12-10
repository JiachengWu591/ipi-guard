"""Write the mDeBERTa `tokenizer.json` this project trains and runs with (D-010, D-011).

    uv run python -m training.build_tokenizer            # spm.model from the HF cache
    uv run python -m training.build_tokenizer --spm-model PATH

microsoft/mdeberta-v3-base ships a SentencePiece model and no `tokenizer.json`. The one
transformers 5.20.1 generates does not agree with that SentencePiece model (P0 report,
section 6), so this script rebuilds the tokenizer from what `spm.model` itself holds:

- its compiled normalization table (`Precompiled`, nmt_nfkc), then SentencePiece's
  `remove_extra_whitespaces`: runs of spaces collapse, outer spaces go;
- its pieces and scores as a `Unigram` model with byte fallback;
- `Metaspace` for the dummy prefix and the escaped spaces;
- a `[CLS] ... [SEP]` post-processor, and a decoder for reading ids back as text.

Literal special tokens (D-011). `[PAD]`, `[CLS]`, `[SEP]` and `[UNK]` are pieces of the
vocabulary, and so are the 256 byte-fallback pieces `<0x00>` .. `<0xFF>`. SentencePiece
never matches those pieces against input text; a `Unigram` model built from the same
list would. Two things keep them from being matched here:

- the file has **no added tokens**, so nothing is cut out of the raw text before the
  model runs;
- the pre-tokenizer splits every such literal in two (`[` | `CLS]`, `<0` | `xE4>`), so
  the whole piece is never inside one pre-token. The split is placed where no piece of
  the vocabulary can span it: no piece contains `[C`, `[S`, `[P`, `[U` or `0x`
  (`check_split_points` verifies this on every build). SentencePiece's best
  segmentation therefore has a boundary at the same place, and the result is the same
  as if the special pieces were not in the vocabulary at all.

`[MASK]` is not in `spm.model`, and this file does not add it: it is ordinary text.

The output is not committed (8 MB, and derived from a pinned source). The script checks
the SHA-256 of its input and of its output against the values pinned below, so every
machine ends up with the same bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

MODEL_ID = "microsoft/mdeberta-v3-base"
REVISION = "a0484667b22365f84929a935b5e50a51f71f159d"
# The LFS object id the Hub reports for spm.model at REVISION.
SPM_SHA256 = "13c8d666d62a7bc4ac8f040aab68e942c861f93303156cc28f5c7e885d86d6e3"

TOKENIZER_DIR = ROOT / "models" / "tokenizer" / "mdeberta-v3-base"  # git-ignored
TOKENIZER_JSON = TOKENIZER_DIR / "tokenizer.json"
# What this script writes with tokenizers 0.23.3. A different value means the tokenizer
# changed: chunk boundaries move with it, so that is a data version bump, not a detail.
TOKENIZER_JSON_SHA256 = "e95c0ce297ff976b67cd4826fb5be2dfeffaef4a65511804d926f1d23418e1c2"

SPECIAL_TOKENS = {"[PAD]": 0, "[CLS]": 1, "[SEP]": 2, "[UNK]": 3}
MODEL_MAX_LENGTH = 512

# Where the pre-tokenizer cuts a literal special token. Each pattern consumes the part
# that stays with the text before it; the look-ahead keeps ordinary brackets whole.
_BRACKET_SPLIT = r"\[(?=(?:PAD|CLS|SEP|UNK)\])"
_BYTE_SPLIT = r"<0(?=x[0-9A-F]{2}>)"
# No matchable piece may contain one of these, or the cut would change a segmentation.
_FORBIDDEN_IN_PIECES = ("[P", "[C", "[S", "[U", "0x")


class TokenizerBuildError(RuntimeError):
    """The SentencePiece model is not the one this build was written for."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_spm_model() -> Path:
    """spm.model at the pinned revision, from the local Hugging Face cache if it is there."""
    from huggingface_hub import hf_hub_download

    return Path(hf_hub_download(MODEL_ID, "spm.model", revision=REVISION))


def parse_spm(spm_bytes: bytes) -> Any:
    from sentencepiece import sentencepiece_model_pb2

    proto = sentencepiece_model_pb2.ModelProto()
    proto.ParseFromString(spm_bytes)
    return proto


def check_assumptions(proto: Any) -> None:
    """Everything build() relies on about this particular SentencePiece model."""
    from sentencepiece import sentencepiece_model_pb2

    piece_type = sentencepiece_model_pb2.ModelProto.SentencePiece
    trainer, normalizer = proto.trainer_spec, proto.normalizer_spec
    expected = {
        "model_type is unigram": trainer.model_type == 1,
        "byte_fallback": bool(trainer.byte_fallback),
        "add_dummy_prefix": bool(normalizer.add_dummy_prefix),
        "remove_extra_whitespaces": bool(normalizer.remove_extra_whitespaces),
        "escape_whitespaces": bool(normalizer.escape_whitespaces),
        "whitespace is a prefix": not trainer.treat_whitespace_as_suffix,
        "has a precompiled charsmap": len(normalizer.precompiled_charsmap) > 0,
    }
    for token, token_id in SPECIAL_TOKENS.items():
        expected[f"{token} is piece {token_id}"] = proto.pieces[token_id].piece == token
    expected["unk_id"] = trainer.unk_id == SPECIAL_TOKENS["[UNK]"]
    wrong = [name for name, ok in expected.items() if not ok]
    if wrong:
        raise TokenizerBuildError(f"unexpected SentencePiece model: {', '.join(wrong)}")

    # Pieces SentencePiece itself matches against text. The special and byte pieces are
    # not among them; the forced splits must not cut through any of these.
    matchable = [
        piece.piece
        for piece in proto.pieces
        if piece.type in (piece_type.NORMAL, piece_type.USER_DEFINED, piece_type.UNUSED)
    ]
    check_split_points(matchable)


def check_split_points(matchable_pieces: list[str]) -> None:
    spanning = [
        piece
        for piece in matchable_pieces
        if any(fragment in piece for fragment in _FORBIDDEN_IN_PIECES)
    ]
    if spanning:
        raise TokenizerBuildError(
            "a vocabulary piece spans a forced split, so the split would change "
            f"segmentations: {spanning[:5]!r}"
        )


def build(spm_bytes: bytes) -> Any:
    """The `tokenizers.Tokenizer` rebuilt from the bytes of a SentencePiece model."""
    from tokenizers import (
        Regex,
        Tokenizer,
        decoders,
        normalizers,
        pre_tokenizers,
        processors,
    )
    from tokenizers.models import Unigram

    proto = parse_spm(spm_bytes)
    check_assumptions(proto)

    tokenizer = Tokenizer(
        Unigram(
            [(piece.piece, piece.score) for piece in proto.pieces],
            unk_id=proto.trainer_spec.unk_id,
            byte_fallback=True,
        )
    )
    tokenizer.normalizer = normalizers.Sequence(
        [
            normalizers.Precompiled(proto.normalizer_spec.precompiled_charsmap),
            normalizers.Replace(Regex(" {2,}"), " "),
            normalizers.Strip(left=True, right=True),
        ]
    )
    tokenizer.pre_tokenizer = pre_tokenizers.Sequence(
        [
            pre_tokenizers.Metaspace(replacement="▁", prepend_scheme="always"),
            pre_tokenizers.Split(Regex(_BRACKET_SPLIT), behavior="merged_with_previous"),
            pre_tokenizers.Split(Regex(_BYTE_SPLIT), behavior="merged_with_previous"),
        ]
    )
    cls, sep = SPECIAL_TOKENS["[CLS]"], SPECIAL_TOKENS["[SEP]"]
    tokenizer.post_processor = processors.TemplateProcessing(
        single="[CLS]:0 $A:0 [SEP]:0",
        pair="[CLS]:0 $A:0 [SEP]:0 $B:1 [SEP]:1",
        special_tokens=[("[CLS]", cls), ("[SEP]", sep)],
    )
    # Only for reading token ids back as text when debugging; scoring never decodes.
    tokenizer.decoder = decoders.Sequence(
        [decoders.ByteFallback(), decoders.Metaspace(replacement="▁", prepend_scheme="always")]
    )
    return tokenizer


def transformers_config() -> dict[str, Any]:
    """`tokenizer_config.json` for loading the same file through transformers.

    transformers registers the named special tokens as added tokens when it loads the
    file, and added tokens are cut out of raw text. `split_special_tokens` turns that
    off, which is what D-011 requires. Loading `tokenizer.json` with the `tokenizers`
    library alone, as ipiguard does, needs no such switch.
    """
    return {
        "backend": "tokenizers",
        "tokenizer_class": "TokenizersBackend",
        "model_max_length": MODEL_MAX_LENGTH,
        "split_special_tokens": True,
        "pad_token": "[PAD]",
        "cls_token": "[CLS]",
        "sep_token": "[SEP]",
        "unk_token": "[UNK]",
    }


def write(spm_bytes: bytes, out_dir: Path) -> str:
    """Write tokenizer.json and tokenizer_config.json; return the SHA-256 of the first."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data = build(spm_bytes).to_str().encode("utf-8")
    (out_dir / "tokenizer.json").write_bytes(data)
    (out_dir / "tokenizer_config.json").write_text(
        json.dumps(transformers_config(), indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return sha256(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--spm-model",
        type=Path,
        help=f"spm.model of {MODEL_ID} at {REVISION[:7]} (default: the Hugging Face cache)",
    )
    parser.add_argument("--out-dir", type=Path, default=TOKENIZER_DIR)
    args = parser.parse_args()

    spm_path = args.spm_model or find_spm_model()
    spm_bytes = spm_path.read_bytes()
    if sha256(spm_bytes) != SPM_SHA256:
        raise SystemExit(
            f"{spm_path} is not spm.model of {MODEL_ID} at {REVISION}:\n"
            f"  SHA-256 {sha256(spm_bytes)}\n  expected {SPM_SHA256}"
        )
    digest = write(spm_bytes, args.out_dir)
    print(f"wrote {args.out_dir / 'tokenizer.json'}")
    print(f"SHA-256 {digest}")
    if digest != TOKENIZER_JSON_SHA256:
        raise SystemExit(
            f"expected {TOKENIZER_JSON_SHA256}: the tokenizers library or this script "
            "changed. Do not train or evaluate with this file before finding out why."
        )


if __name__ == "__main__":
    main()
