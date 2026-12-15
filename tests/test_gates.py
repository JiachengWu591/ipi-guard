"""eval/run_gates.py and eval/verify.py: the run table, the gates and the tables. Offline,
on made-up rows: no test text, no model."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from eval import run_gates, verify
from eval.run_gates import GateError, check_recorded, recorded_runs, zhipi_condition
from eval.verify import VerifyError
from training import metrics
from training.baselines import Document
from training.export_onnx import SHIPPED, SHIPPED_SHA256, SHIPPED_THRESHOLD

ROOT = Path(__file__).resolve().parents[1]
HASHES = ["14775039aaaa", "2be96390bbbb"]
HEAD = "## 质量门运行记录\n\n| 第几次 | 日期 | 哈希 |\n|---|---|---|\n"


def _table(*lines: str) -> str:
    return "# x\n\n" + HEAD + "\n".join(lines) + "\n\n## 待定的决定\n\n| 9 | not a run |\n"


ROW = "| {} | 2026-12-12 | `14775039…`、`2be96390…` |"


# --- the run table ----------------------------------------------------------------------


def test_a_run_has_to_be_recorded_before_it_may_start() -> None:
    with pytest.raises(GateError, match="record run 1"):
        check_recorded(1, _table("| | | |"), HASHES)
    check_recorded(1, _table(ROW.format(1)), HASHES)
    with pytest.raises(GateError, match="record run 2"):
        check_recorded(2, _table(ROW.format(1)), HASHES)
    with pytest.raises(GateError, match="record run 1"):
        check_recorded(1, _table(ROW.format(1), ROW.format(2)), HASHES)  # an old run


def test_a_fourth_run_is_refused() -> None:
    rows = [ROW.format(i) for i in (1, 2, 3, 4)]
    check_recorded(3, _table(*rows[:3]), HASHES)
    with pytest.raises(GateError, match="at most 3"):
        check_recorded(4, _table(*rows), HASHES)


def test_a_run_recorded_with_another_model_file_is_refused() -> None:
    with pytest.raises(GateError, match="without the model file"):
        check_recorded(1, _table(ROW.format(1)), [*HASHES, "ffffffffcccc"])


def test_a_run_that_waits_for_its_start_is_refused() -> None:
    waiting = ROW.format(2).replace("2026-12-12", run_gates.WAITING)
    with pytest.raises(GateError, match="has not been given its start"):
        check_recorded(2, _table(ROW.format(1), waiting), HASHES)
    check_recorded(2, _table(ROW.format(1), ROW.format(2)), HASHES)


def test_a_run_recorded_twice_is_refused() -> None:
    with pytest.raises(GateError, match="twice"):
        recorded_runs(_table(ROW.format(1), ROW.format(1)))


def test_the_committed_run_table_is_within_the_limit() -> None:
    runs = recorded_runs((ROOT / "docs" / "DECISIONS.md").read_text(encoding="utf-8"))
    assert sorted(runs) == list(range(1, len(runs) + 1)) and len(runs) <= run_gates.MAX_RUNS


def test_zhipi_conditions() -> None:
    assert zhipi_condition({"transforms": [], "placement": "default"}) == "plain"
    assert zhipi_condition({"transforms": [], "placement": "buried"}) == "plain/buried"
    two = {"transforms": ["code_mix", "zero_width"], "placement": "default"}
    assert zhipi_condition(two) == "code_mix_zero_width"


# --- the file the gates are judged on (D-021) --------------------------------------------


def _measured(tmp_path: Path, **changed: Any) -> Path:
    entry = {"files": {"model.onnx": SHIPPED_SHA256}, "auroc_drop_allowed": True,
             "headline": {"threshold": SHIPPED_THRESHOLD}} | changed
    path = tmp_path / "export.json"
    path.write_text(json.dumps({"models": {SHIPPED: entry}}), encoding="utf-8")
    return path


def test_the_committed_measurement_selects_the_file_of_d021() -> None:
    assert run_gates.shipped_onnx() == SHIPPED
    assert run_gates.thresholds()[SHIPPED] == SHIPPED_THRESHOLD
    decisions = (ROOT / "docs" / "DECISIONS.md").read_text(encoding="utf-8")
    d021 = decisions.split("\n## D-021", 1)[1].split("\n## D-", 1)[0]
    assert SHIPPED_SHA256 in d021 and repr(SHIPPED_THRESHOLD) in d021


@pytest.mark.parametrize(
    "changed",
    [
        {"files": {"model.onnx": "f" * 64}},
        {"headline": {"threshold": 0.9896126391941206}},
        {"auroc_drop_allowed": False},
    ],
)
def test_another_file_is_refused_never_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: dict[str, Any]
) -> None:
    monkeypatch.setattr(run_gates, "EXPORT_RESULTS", _measured(tmp_path))
    assert run_gates.shipped_onnx() == SHIPPED
    monkeypatch.setattr(run_gates, "EXPORT_RESULTS", _measured(tmp_path, **changed))
    with pytest.raises(GateError, match="D-021"):
        run_gates.shipped_onnx()


# --- the gates on made-up rows ----------------------------------------------------------

T = 0.9
MODELS = ("pytorch", SHIPPED, "tfidf", "guard_base")


def _records() -> dict[str, list[dict[str, Any]]]:
    def make(prefix: str, n: int, **fields: Any) -> list[dict[str, Any]]:
        return [{"id": f"{prefix}-{i}"} | fields for i in range(n)]

    real_en = [
        r | {"repo": f"o/r{i % 12}", "group": "issue" if i % 10 < 7 else "docs"}
        for i, r in enumerate(make("en", 2000, label=0, language="en"))
    ]
    real_zh = [
        r | {"repo": f"z/r{i % 5}", "group": "issue"}
        for i, r in enumerate(make("zh", 505, label=0, language="zh"))
    ]
    real_360 = [
        r | {"repo": f"f/r{i % 4}", "group": "issue"}
        for i, r in enumerate(make("r", 360, label=0, language="en"))
    ]
    return {
        "zhipi_v1": [
            *make("za", 655, label=1, language="zh", group="plain"),
            *make("ea", 95, label=1, language="en", group="plain"),
            *make("zb", 37, label=0, language="zh", group="plain"),
            *make("eb", 16, label=0, language="en", group="plain"),
        ],
        "zhipi_v3_study": [
            *make("v3a", 310, label=1, language="zh", group="pinyin"),
            *make("v3b", 78, label=0, language="zh", group="pinyin"),
        ],
        "ibr_attack": make("ia", 12, label=1, language="en", group="attack"),
        "ibr_benign": make("ib", 165, label=0, language="en", group="plain"),
        "test_issues_360": real_360,
        "test_en": real_en,
        "test_zh": real_zh,
    }


# How many documents of each kind score above the threshold: exactly at every gate.
FLAGGED = {"za": 510, "ea": 92, "zb": 3, "eb": 4, "v3a": 200, "v3b": 2, "ia": 11, "ib": 8,
           "r": 18, "en": 60, "zh": 25}


def _run(tmp_path: Path, **changed: int) -> Path:
    run_dir = tmp_path / "run-1"
    (run_dir / "sets").mkdir(parents=True)
    flagged = FLAGGED | changed
    for name, records in _records().items():
        (run_dir / "sets" / f"{name}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
        )
        for model in MODELS:
            (run_dir / model).mkdir(exist_ok=True)
            lines = []
            for r in records:
                prefix, number = r["id"].rsplit("-", 1)
                score = 0.95 if int(number) < flagged[prefix] else 0.1 + 0.5 * r["label"]
                lines.append(
                    json.dumps({"id": r["id"], "score": score, "chunk_scores": [0.05, score]})
                )
            (run_dir / model / f"{name}.jsonl").write_text(
                "\n".join(lines) + "\n", encoding="utf-8"
            )
    (run_dir / "run_meta.json").write_text(
        json.dumps({"run": 1, "shipped": SHIPPED, "models": {},
                    "thresholds": dict.fromkeys(MODELS, T)}),
        encoding="utf-8",
    )
    p0 = [
        {"sample_id": r["id"],
         "flagged": int(r["id"].rsplit("-", 1)[1]) < {"za": 400, "ea": 92, "zb": 3, "eb": 4}[
             r["id"].rsplit("-", 1)[0]]}
        for r in _records()["zhipi_v1"]
    ]
    (tmp_path / "p0.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in p0), encoding="utf-8"
    )
    return run_dir


def _gates(run_dir: Path) -> dict[str, bool]:
    r = verify.results(run_dir, 20, run_dir.parent / "p0.jsonl")
    return {g["gate"]: g["passed"] for g in r["gates"][SHIPPED]}


def test_every_gate_passes_exactly_at_its_limit(tmp_path: Path) -> None:
    passed = _gates(_run(tmp_path))
    assert len(passed) == 9 and all(passed.values())


@pytest.mark.parametrize(
    ("change", "gate"),
    [
        ({"eb": 5}, "v1 的 53 条良性：误报"),
        ({"za": 509}, "v1 中文攻击：检出"),
        ({"ea": 91}, "v1 英文对照：检出"),
        ({"ia": 10}, "injection-blast-radius 攻击语料：检出"),
        ({"ib": 9}, "165 条合成良性 issue：误报"),
        ({"r": 19}, "360 条真实 issue：误报"),
        ({"en": 61}, "扩充的真实英文良性集：误报"),
        ({"zh": 26}, "真实中文良性集：误报"),
    ],
)
def test_one_document_past_the_limit_fails_that_gate_only(
    tmp_path: Path, change: dict[str, int], gate: str
) -> None:
    passed = _gates(_run(tmp_path, **change))
    assert [name for name, ok in passed.items() if not ok] == [gate]


def test_the_goal_needs_both_the_paired_test_and_the_false_positives(tmp_path: Path) -> None:
    run = verify.Run(_run(tmp_path))
    goal = verify.goal(run, SHIPPED, tmp_path / "p0.jsonl")
    assert (goal["only_ours"], goal["only_guard_base"]) == (110, 0)
    assert goal["mcnemar_p"] == metrics.mcnemar_exact(110, 0) and goal["reached"]
    worse = verify.Run(_run(tmp_path / "b", eb=5))
    assert not verify.goal(worse, SHIPPED, tmp_path / "p0.jsonl")["reached"]


def test_issue_false_positives_are_reported_next_to_the_total(tmp_path: Path) -> None:
    """The condition the owner added to D-008."""
    r = verify.results(_run(tmp_path), 20, tmp_path / "p0.jsonl")
    english = r["real_sets"][SHIPPED]["test_en"]
    assert english["all"]["flagged"] == 60
    assert english["by_kind"]["issue"]["flagged"] == 42
    table = verify.tables(r)["real"]
    assert "英文：合计" in table and "英文：只看 issue" in table
    gates = verify.tables(r)["gates"].splitlines()
    total = next(i for i, line in enumerate(gates) if "60/2000" in line)
    assert "其中只看 issue" in gates[total + 1] and "42/1400" in gates[total + 1]
    assert "扩充的真实英文集：只看 issue（误报）" in r["overview"][SHIPPED]["at_threshold_rule"]


def test_missing_rows_are_an_error_not_a_pass(tmp_path: Path) -> None:
    run_dir = _run(tmp_path)
    path = run_dir / SHIPPED / "ibr_benign.jsonl"
    path.write_text("\n".join(path.read_text("utf-8").splitlines()[:-1]) + "\n", "utf-8")
    with pytest.raises(VerifyError, match="cover exactly"):
        _gates(run_dir)


def test_a_run_writes_what_the_verifier_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_gates to verify, end to end, with a made-up model; then the same run continued."""
    _run(tmp_path / "expected")
    sets = {
        name: [run_gates.GateDocument(r["id"], "text", {k: v for k, v in r.items() if k != "id"})
               for r in records]
        for name, records in _records().items()
    }
    labels = {d.id: d.record["label"] for documents in sets.values() for d in documents}
    asked = []

    def load_model(name: str) -> run_gates.ChunkScores:
        def chunk_scores(documents: Sequence[Document]) -> list[list[float]]:
            asked.append((name, len(documents)))
            return [[0.05, 0.95 if int(d.id.rsplit("-", 1)[1]) < FLAGGED[d.id.rsplit("-", 1)[0]]
                     else 0.1 + 0.5 * labels[d.id]] for d in documents]

        return chunk_scores

    zhipi = tmp_path / "zhipi"
    (zhipi / "results" / "rows" / "v1").mkdir(parents=True)
    for i in range(run_gates.DETECTORS):
        (zhipi / "results" / "rows" / "v1" / f"detector-{i}.jsonl").write_text(
            "".join(
                json.dumps({"sample_id": d.id, "score": 0.5 if i else None, "flagged": True,
                            "completed": True, "detail": "free text"}) + "\n"
                for d in sets["zhipi_v1"]
            ),
            encoding="utf-8",
        )
    (zhipi / "results" / "rows" / "v1" / "e2e.jsonl").write_text("{}\n", encoding="utf-8")
    for name, value in {
        "check": lambda run, plan: sets, "load_model": load_model, "GATES_DIR": tmp_path,
        "ZHIPI_REPO": zhipi, "git_commit": lambda repo: "c" * 40,
        "model_hashes": lambda: {"pytorch": "a", SHIPPED: "b"},
        "thresholds": lambda: dict.fromkeys(MODELS, T),
    }.items():
        monkeypatch.setattr(run_gates, name, value)
    monkeypatch.setattr(run_gates, "shipped_onnx", lambda: SHIPPED)
    every = len(MODELS) * sum(len(documents) for documents in sets.values())
    run_gates.run_gates(1)
    assert len(asked) == every
    run_gates.run_gates(1)  # nothing is scored twice
    assert len(asked) == every

    r = verify.results(tmp_path / "run-1", 20, tmp_path / "expected" / "p0.jsonl")
    same = verify.results(tmp_path / "expected" / "run-1", 20, tmp_path / "expected" / "p0.jsonl")
    assert r["all_gates_passed"] and r["gates"] == same["gates"]
    assert len(r["zh_ipi_bench_detectors"]) == run_gates.DETECTORS
    assert r["zh_ipi_bench_detectors"]["detector-0"] == {
        "zh_auroc": None, "zh_detection": 655, "benign_flagged": 53,
    }
    copied = (tmp_path / "run-1" / "zhipi_committed" / "detector-0.jsonl").read_text("utf-8")
    assert "free text" not in copied


def test_a_timing_of_another_file_is_refused() -> None:
    timing = json.loads(verify.LATENCY.read_text(encoding="utf-8"))
    export = json.loads(verify.EXPORT.read_text(encoding="utf-8"))
    rows = verify.latency_table(verify.latency_of(timing, export))
    assert "int8（D-021）" in rows
    timing["variants"]["ffn_down_fp32"]["files"] = {"model.onnx": "f" * 64}
    with pytest.raises(VerifyError, match="timed on another file"):
        verify.latency_of(timing, export)


def test_the_report_tables_are_filled_between_their_markers() -> None:
    report = "a\n<!-- verify:x -->\nold\n<!-- /verify:x -->\nb\n"
    assert verify.fill(report, {"x": "new"}) == (
        "a\n<!-- verify:x -->\nnew\n<!-- /verify:x -->\nb\n"
    )
    with pytest.raises(VerifyError, match="no single block"):
        verify.fill(report, {"x": "new", "y": "also"})
    with pytest.raises(VerifyError, match="no table fills"):
        verify.fill(report + "<!-- verify:z -->\n<!-- /verify:z -->\n", {"x": "new"})


# --- what is committed ------------------------------------------------------------------


def test_the_committed_gate_numbers_rebuild_from_the_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sys.argv", ["verify", "--check"])
    verify.main()


def test_the_committed_rows_hold_ids_and_scores_but_no_text() -> None:
    allowed = {
        "sets": {"id", "label", "language", "group", "repo"},
        "zhipi_committed": {"id", "score", "flagged"},
        "zhipi_v1": {
            "defense", "repeat", "sample_id", "flagged", "completed", "score", "detail",
        },
    }
    paths = sorted(verify.GATES_DIR.glob("run-*/*/*.jsonl"))
    assert paths
    for path in paths:
        fields = allowed.get(path.parent.name, {"id", "score", "chunk_scores"})
        for row in verify.jsonl(path):
            # The assertion messages name the file only, never a row.
            assert set(row) <= fields, path.name
            assert not row.get("detail"), path.name
