"""The numbers behind the route C plan, from committed scores."""

from __future__ import annotations

import json

import pytest

from eval import route_c_numbers as plan


def test_the_last_chunk_is_counted_apart_from_the_others() -> None:
    found = plan.ends([[0.9], [0.1, 0.9], [0.9, 0.9, 0.1], [0.2, 0.2], [0.9, 0.8]])
    assert found["documents"] == 4  # the first has one chunk: no last one to compare
    assert (found["last_chunks"]["flagged"], found["last_chunks"]["documents"]) == (2, 4)
    assert (found["other_chunks"]["flagged"], found["other_chunks"]["documents"]) == (3, 5)
    assert found["flagged_documents"] == 3
    assert found["flagged_only_by_the_last_chunk"] == 1


def test_a_total_takes_the_sources_with_the_prefix() -> None:
    strata = {"email/a": [1, 10], "email/b": [2, 10], "web/c": [5, 10]}
    assert plan.total(strata, "email/")["flagged"] == 3
    assert plan.total(strata)["documents"] == 30


def test_the_committed_numbers() -> None:
    committed = json.loads(plan.RESULTS.read_text(encoding="utf-8"))
    assert json.loads(json.dumps(plan.report())) == committed
    at = committed["thresholds"]
    # Numbers other reports already give: P1e-pilot.md (899, 201, 109, 9) and D-029 (4).
    half = at["fixed_0.5"]
    assert (half["attacks"]["en"]["flagged"], half["attacks"]["zh"]["flagged"]) == (899, 201)
    alarms = half["false_alarms"]
    assert [alarms[k]["flagged"] for k in ("val_hard_negatives", "dev_real", "agent_files")] == [
        109, 9, 4]
    assert at["d003_rule"]["threshold"] == pytest.approx(0.9991586959142443)
