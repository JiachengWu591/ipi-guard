"""The model files: which ones, where they are, and whether they work on this machine.

The weights are Horizon Labs' `prompt-injection-guard-base` v2.3.1, converted to ONNX and not
trained by this project (DECISIONS.md D-033 in the repository). Two files hold the same model:

- `fp32`: the default. Not quantized, and gives the original's scores;
- `int8`: a third of the size and faster, but it works on some machines only.

Every file is checked against the SHA-256 below each time it is loaded, wherever it came from.
A file that differs is refused. After loading, a few fixed texts are scored and compared with
the scores recorded for this file. A model that fails is refused too. That is needed for int8:
its arithmetic comes out differently from one processor and one version of ONNX Runtime to
another, without any error. Whether the processor has VNNI instructions does not decide it
(D-040, which made fp32 the default for this reason).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

from ipiscan.chunking import ChunkingError, Tokenizer, chunk_text, load_tokenizer
from ipiscan.errors import DownloadError, ModelError

MODEL_DIR_VARIABLE = "IPISCAN_MODEL_DIR"
# Where the files are fetched from, and the exact commit: never a branch, whose files could change
# under a released package. The hashes below are checked on top of that. A new model is a new
# version of this package.
REPOSITORY = "JiachengWu591/prompt-injection-guard-base-onnx"
REVISION = "0c9df8fd07ebb41037ed1eacbc4ac9a07dc460fd"


@dataclass(frozen=True)
class ModelFile:
    path: str  # inside the model folder, and inside the repository
    sha256: str


TOKENIZER = ModelFile(
    "tokenizer.json", "3e95c94d4de293becc57d230b155669acad008c5adcda49f5c864058fb5f22f1")
VARIANTS = {
    "fp32": ModelFile("fp32/model.onnx",
                      "1c4c9d1ce090e4e4fce2d6504bc58aaccba2ae5a090b8653f0a9bd771e460b69"),
    "int8": ModelFile("int8/model.onnx",
                      "f6bff6330f60348baff309e551076ae8a705c039ee1d2164482bad60215272cf"),
}
DEFAULT_VARIANT = "fp32"

# The versions of the tokenizers library whose tokens were compared with the original's. The same
# range stands in pyproject.toml, but an installer can be told to ignore that (D-039).
TOKENIZERS = "tokenizers>=0.22.0,<1"
TOKENIZERS_FROM, TOKENIZERS_BELOW = (0, 22), (1,)

# How far a logit may be from the recorded one. Machines with the same instructions differ by
# far less; see `ipiscan/selfcheck.json` for the texts.
SELF_CHECK_TOLERANCE = 0.02

Fetch = Callable[[str], Path]


class Model(Protocol):
    """What a scan needs: a tokenizer, and two logits (no injection, injection) per chunk."""

    @property
    def tokenizer(self) -> Tokenizer: ...

    def logits(self, input_ids: Sequence[int]) -> tuple[float, float]: ...


# --- finding the files ------------------------------------------------------------------


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1 << 22):
            digest.update(block)
    return digest.hexdigest()


def checked(path: Path, expected: ModelFile) -> Path:
    if not path.is_file():
        raise ModelError(f"no model file at {path}")
    try:
        found = sha256_of(path)
    except OSError as error:
        raise ModelError(f"cannot read {path}: {error}") from error
    if found != expected.sha256:
        raise ModelError(
            f"{path} is not the published {expected.path} (SHA-256 {found[:12]}..., expected "
            f"{expected.sha256[:12]}...); delete it and fetch it again")
    return path


def not_allowed(error: Exception) -> bool:
    """Hugging Face gives the same answer for a repository that does not exist and for a private
    one this machine may not read. By name, because the library has moved the class around."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    return status == 401 or any(
        kind.__name__ == "RepositoryNotFoundError" for kind in type(error).__mro__)


def from_hugging_face(name: str) -> Path:
    """One file of the pinned revision, from the local cache or over the network."""
    from huggingface_hub import hf_hub_download

    try:
        return Path(hf_hub_download(REPOSITORY, name, revision=REVISION))
    except Exception as error:  # the library raises many kinds, network errors among them
        if not_allowed(error):
            raise DownloadError(
                f"Hugging Face does not let this machine read {REPOSITORY}: it is private, or "
                "there is no such repository. If your account may read it, log in with "
                "'hf auth login'. Or use a copy of the files: pass model_dir (--model-dir) or set "
                f"{MODEL_DIR_VARIABLE}") from error
        raise DownloadError(f"could not fetch {name} from {REPOSITORY}: {error}") from error


def find_files(variant: str = DEFAULT_VARIANT, model_dir: str | Path | None = None,
               fetch: Fetch = from_hugging_face) -> tuple[Path, Path]:
    """The model and the tokenizer, checked. A folder that is named is never left for the
    network: if a file is missing there, that is an error."""
    if variant not in VARIANTS:
        raise ModelError(f"unknown variant {variant!r}; there are {', '.join(VARIANTS)}")
    folder = model_dir if model_dir is not None else os.environ.get(MODEL_DIR_VARIABLE)
    wanted = (VARIANTS[variant], TOKENIZER)
    if folder:
        model, tokenizer = (checked(Path(folder) / one.path, one) for one in wanted)
    else:
        model, tokenizer = (checked(fetch(one.path), one) for one in wanted)
    return model, tokenizer


# --- loading them -----------------------------------------------------------------------


class OnnxModel:
    """The model on the CPU, one chunk per call: the way its accuracy was measured."""

    def __init__(self, model: Path, tokenizer: Path, threads: int = 0) -> None:
        try:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            options.log_severity_level = 3
            if threads:
                options.intra_op_num_threads = threads
            self._session: Any = ort.InferenceSession(
                str(model), options, providers=["CPUExecutionProvider"])
        except Exception as error:  # onnxruntime raises its own kinds, RuntimeError among them
            raise ModelError(f"ONNX Runtime cannot load {model}: {error}") from error
        try:
            self._tokenizer = load_tokenizer(tokenizer)
        except Exception as error:  # the tokenizers library raises a bare Exception
            raise ModelError(f"cannot load the tokenizer {tokenizer}: {error}") from error

    @property
    def tokenizer(self) -> Tokenizer:
        return self._tokenizer

    def logits(self, input_ids: Sequence[int]) -> tuple[float, float]:
        import numpy as np

        ids = np.asarray([list(input_ids)], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": np.ones_like(ids)}
        try:
            (out,) = self._session.run(["logits"], feed)
            clean, injection = (float(x) for x in out[0])
        except Exception as error:
            raise ModelError(f"the model failed on a chunk: {error}") from error
        return clean, injection


def check_tokenizers_version() -> None:
    """Refuse a version this package was not made for, and say which one to install."""
    try:
        import tokenizers
    except Exception as error:  # a broken installation raises more than ImportError
        raise ModelError(f"the tokenizers library cannot be loaded: {error}. Install it with: "
                         f'python -m pip install "{TOKENIZERS}"') from error
    found = str(getattr(tokenizers, "__version__", "of an unknown version"))
    numbers = tuple(int(n) for n in re.findall(r"\d+", found)[:2])
    if not TOKENIZERS_FROM <= numbers < TOKENIZERS_BELOW:
        raise ModelError(
            f"tokenizers {found} is installed, and this version of ipiscan does not work with it. "
            f'Install one that fits: python -m pip install "{TOKENIZERS}"')


def recorded_scores(variant: str) -> list[dict[str, Any]]:
    text = resources.files("ipiscan").joinpath("selfcheck.json").read_text(encoding="utf-8")
    found: list[dict[str, Any]] = json.loads(text)[variant]
    return found


def advice(variant: str) -> str:
    """What to do about a file that does not give its recorded scores on this machine."""
    if variant == DEFAULT_VARIANT:
        return (f"That is not expected of {variant}, the default file, on any machine. Please "
                "report it with the processor and the version of onnxruntime")
    return (f"The {variant} file works on some machines only: its arithmetic depends on the "
            f"processor and on the version of onnxruntime. Use the default file, {DEFAULT_VARIANT}:"
            f" leave out '--variant {variant}' (variant={variant!r})")


def self_check(model: Model, recorded: Sequence[dict[str, Any]], variant: str = DEFAULT_VARIANT,
               tolerance: float = SELF_CHECK_TOLERANCE) -> None:
    """Refuse a model that does not give the recorded logits on this machine."""
    if not recorded:
        raise ModelError("there are no recorded scores to check the model against")
    for one in recorded:
        try:
            (chunk,) = chunk_text(model.tokenizer, one["text"])
        except (ChunkingError, ValueError) as error:
            raise ModelError(f"the self-check cannot be run: {error}") from error
        found = model.logits(chunk.input_ids)
        gaps = [abs(a - b) for a, b in zip(found, one["logits"], strict=True)]
        if not all(gap <= tolerance for gap in gaps):  # "not a number" is never within it
            raise ModelError(
                "on this machine the model does not give its recorded scores (off by "
                f"{' and '.join(f'{gap:.3f}' for gap in gaps)}). {advice(variant)}")


def load(variant: str = DEFAULT_VARIANT, model_dir: str | Path | None = None, threads: int = 0,
         fetch: Fetch = from_hugging_face) -> OnnxModel:
    check_tokenizers_version()  # first, so that nobody downloads the model only to be told this
    model = OnnxModel(*find_files(variant, model_dir, fetch), threads=threads)
    self_check(model, recorded_scores(variant), variant)
    return model
