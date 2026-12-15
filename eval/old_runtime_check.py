"""Does the released file give the same scores on another ONNX Runtime? (D-033)

    uv run python -m eval.old_runtime_check write      # token ids and scores, this runtime
    uv run --isolated --no-project --python 3.12 --with onnxruntime==1.23.0 \
        --with tokenizers==0.22.0 python eval/old_runtime_check.py compare

`pyproject.toml` promises these lowest versions. The second command runs in an environment of
its own and needs nothing of this repository but the two files it reads. Val texts only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = ROOT / "data" / "real" / "route_c" / "runtime_check.json"  # git-ignored
MODELS = ROOT / "models" / "ipiscan"
DOCUMENTS = 60


def session_of(variant: str) -> Any:
    import onnxruntime as ort

    return ort.InferenceSession(str(MODELS / variant / "model.onnx"),
                                providers=["CPUExecutionProvider"])


def logits(session: Any, ids: list[int]) -> list[float]:
    import numpy as np

    feed = np.asarray([ids], dtype=np.int64)
    (out,) = session.run(["logits"], {"input_ids": feed, "attention_mask": np.ones_like(feed)})
    return [float(x) for x in out[0]]


def write() -> None:
    from ipiscan.chunking import chunk_text, load_tokenizer
    from training.baselines import val_documents

    tokenizer = load_tokenizer(MODELS / "tokenizer.json")
    texts = [d.text for d in val_documents()[::14][:DOCUMENTS]]
    texts += ["a<eos>b <unused5> [@BOS@]", "\x1b]0;hidden\x07 x", "全角ａｂｃ，零宽\u200b字符"]
    rows: list[dict[str, Any]] = [
        {"text": t, "ids": [list(c.input_ids) for c in chunk_text(tokenizer, t)]} for t in texts]
    out = {}
    for variant in ("int8", "fp32"):
        session = session_of(variant)
        out[variant] = [[logits(session, ids) for ids in r["ids"]] for r in rows]
    EXPECTED.write_text(json.dumps({"rows": rows, "logits": out}), encoding="utf-8")
    print(f"{len(rows)} texts, {sum(len(r['ids']) for r in rows)} chunks")


def compare() -> None:
    import onnxruntime as ort
    import tokenizers

    saved = json.loads(EXPECTED.read_text(encoding="utf-8"))
    tokenizer = tokenizers.Tokenizer.from_file(str(MODELS / "tokenizer.json"))
    wrong = 0
    for row in saved["rows"]:
        ids = tokenizer.encode(row["text"], add_special_tokens=False).ids
        whole = [i for n, c in enumerate(row["ids"]) for i in (c[1:-1] if n == 0 else c[129:-1])]
        wrong += ids != whole
    print(f"tokenizers {tokenizers.__version__}: {wrong} of {len(saved['rows'])} texts differ")
    for variant, expected in saved["logits"].items():
        session = session_of(variant)
        gap = max(abs(a - b) for row, per_chunk in zip(saved["rows"], expected, strict=True)
                  for ids, want in zip(row["ids"], per_chunk, strict=True)
                  for a, b in zip(logits(session, ids), want, strict=True))
        print(f"onnxruntime {ort.__version__}, {variant}: largest logit difference {gap:.6f}")


if __name__ == "__main__":
    {"write": write, "compare": compare}[sys.argv[1]]()
