"""training/export_onnx.py without a model: the checks, and the committed val numbers."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from training import export_onnx
from training.baselines import Document
from training.export_onnx import (
    ExportError,
    check_documents,
    export_passes,
    injection_probability,
    max_errors,
    report,
)

ROOT = Path(__file__).resolve().parents[1]


def test_injection_probability_is_the_softmax_of_the_second_class() -> None:
    assert injection_probability([0.0, 0.0]) == 0.5
    assert injection_probability([1.0, 3.0]) == pytest.approx(1 / (1 + math.exp(-2)))
    assert injection_probability([-800.0, 800.0]) == 1.0  # no overflow


@pytest.mark.parametrize("logits", [[float("nan"), 0.0], [0.0, float("inf")], [1.0], []])
def test_a_broken_model_output_is_an_error_never_a_low_score(logits: list[float]) -> None:
    with pytest.raises(ExportError):
        injection_probability(logits)


def test_the_export_check_uses_the_larger_of_both_errors() -> None:
    errors = max_errors([[0.0, 1.0], [2.0, -1.0]], [[0.0, 1.0], [2.0, -1.0005]])
    assert errors["logit"] == pytest.approx(0.0005)
    assert export_passes({"logit": 1e-3, "probability": 1e-4})
    assert not export_passes({"logit": 1.1e-3, "probability": 0.0})
    assert not export_passes({"logit": 0.0, "probability": 1.1e-4})
    with pytest.raises(ExportError):
        max_errors([], [])


def test_check_documents_do_not_depend_on_the_input_order() -> None:
    documents = [Document(f"val-{i:05d}", "") for i in range(50)]
    chosen = check_documents(documents, 10)
    assert chosen == check_documents(documents[::-1], 10) and len(chosen) == 10
    with pytest.raises(ExportError):
        check_documents(documents, 51)


# --- the committed measurement ----------------------------------------------------------

committed = pytest.mark.skipif(
    not export_onnx.RESULTS.exists(), reason="the val measurement is not committed yet"
)


@committed
def test_the_committed_val_numbers_come_from_the_committed_rows() -> None:
    saved = json.loads(export_onnx.RESULTS.read_text(encoding="utf-8"))
    rebuilt = json.loads(json.dumps(report(resamples=0)))
    for name, entry in rebuilt["models"].items():
        for key, value in entry.items():
            if key != "val_auroc":  # holds the bootstrap intervals, left out here
                assert saved["models"][name][key] == value, (name, key)
    assert saved["export_check"]["passed"]
    assert saved["shipped"] == rebuilt["shipped"]


@committed
def test_only_the_default_int8_loses_too_much_auroc() -> None:
    models = json.loads(export_onnx.RESULTS.read_text(encoding="utf-8"))["models"]
    allowed = {n: models[n]["auroc_drop_allowed"] for n in export_onnx.ONNX_MODELS}
    assert allowed == {"onnx_fp32": True, "onnx_int8": False, export_onnx.SHIPPED: True}


@committed
def test_the_file_that_ships_is_the_one_the_study_measured() -> None:
    for split in ("val", "dev_real"):
        shipped = export_onnx.ROWS_DIR / export_onnx.SHIPPED / f"{split}.jsonl"
        study = export_onnx.ROWS_DIR / "quantization" / "ffn_down_fp32" / f"{split}.jsonl"
        assert shipped.read_text(encoding="utf-8") == study.read_text(encoding="utf-8")


@committed
def test_every_frozen_threshold_is_in_the_decision_log() -> None:
    saved = json.loads(export_onnx.RESULTS.read_text(encoding="utf-8"))
    decisions = (ROOT / "docs" / "DECISIONS.md").read_text(encoding="utf-8")
    for entry in saved["models"].values():
        assert repr(entry["headline"]["threshold"]) in decisions
