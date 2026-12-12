"""eval/quantization_study.py: the committed summary comes from the committed rows. Offline."""

from __future__ import annotations

import json

import pytest

from eval import quantization_study as study


@pytest.mark.skipif(not study.RESULTS.exists(), reason="the study is not committed")
def test_the_committed_study_can_be_rebuilt() -> None:
    saved = json.loads(study.RESULTS.read_text(encoding="utf-8"))
    assert saved == json.loads(json.dumps(study.report()))
    assert set(saved["variants"]) == set(study.VARIANTS)


@pytest.mark.skipif(not study.TIMING.exists(), reason="the study is not committed")
def test_every_variant_was_timed_on_the_files_of_one_export() -> None:
    timing = json.loads(study.TIMING.read_text(encoding="utf-8"))
    assert set(timing["variants"]) == set(study.VARIANTS)
    assert timing["variants"]["fp32"]["files"] == timing["fp32_files"]
