"""The second gate run and the half that is scored once: every safeguard, on made-up data."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from eval import gate_run_2 as second
from eval import readme, run_gates, sealed_half, verify
from eval.external_clean import scored_rows
from eval.gate_run_2 import LEAST_FOUND, stop_conditions
from eval.run_gates import GateDocument, GateError, Plan, score_set
from tests.test_gates import FLAGGED, _records
from training.baselines import Document
from training.convert import FP32, INT8

KNOWN_V22 = {"za": 503, "ea": 92, "zb": 3, "eb": 4, "ia": 11, "ib": 6, "r": 9, "en": 40, "zh": 8,
             "v3a": 187, "v3b": 8}


# --- one document at a time -------------------------------------------------------------


def _documents(n: int) -> list[Document]:
    return [Document(f"d-{i}", f"text {i}") for i in range(n)]


class Model:
    def __init__(self, stops_after: int | None = None) -> None:
        self.asked: list[str] = []
        self.stops_after = stops_after

    def __call__(self, documents: Sequence[Document]) -> list[list[float]]:
        if len(self.asked) == self.stops_after:
            raise KeyboardInterrupt
        self.asked += [d.id for d in documents]
        return [[0.1, 0.2 + int(d.id[2:]) / 100] for d in documents]


def test_a_set_that_broke_off_goes_on_with_the_next_document(tmp_path: Path) -> None:
    path, documents = tmp_path / "m" / "s.jsonl", _documents(9)
    first = Model(stops_after=4)
    with pytest.raises(KeyboardInterrupt):
        score_set(path, documents, first)
    assert not path.exists() and first.asked == [f"d-{i}" for i in range(4)]
    again = Model()
    assert score_set(path, documents, again) == 5
    assert again.asked == [f"d-{i}" for i in range(4, 9)]  # nothing twice
    whole = tmp_path / "whole.jsonl"
    score_set(whole, documents, Model())
    assert path.read_bytes() == whole.read_bytes()
    assert score_set(path, documents, Model(stops_after=0)) == 0  # finished: no model is asked
    assert not list(tmp_path.rglob("*.partial"))


def test_a_line_cut_while_it_was_written_is_taken_off(tmp_path: Path) -> None:
    path, documents = tmp_path / "s.jsonl", _documents(3)
    score_set(tmp_path / "whole.jsonl", documents, Model())
    data = (tmp_path / "whole.jsonl").read_bytes()
    second_line = data.index(b"\n") + 1
    (tmp_path / "s.jsonl.partial").write_bytes(data[: second_line + 12])
    model = Model()
    assert score_set(path, documents, model) == 2 and model.asked == ["d-1", "d-2"]
    assert path.read_bytes() == data


def test_a_partial_file_of_other_documents_is_refused(tmp_path: Path) -> None:
    with pytest.raises(KeyboardInterrupt):
        score_set(tmp_path / "s.jsonl", _documents(5), Model(stops_after=2))
    with pytest.raises(GateError, match="first documents"):
        score_set(tmp_path / "s.jsonl", _documents(5)[1:], Model())


# --- the same test sets as in run 1 -----------------------------------------------------


def _git(repo: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=a", "-c", "user.email=a@example.com", "-c",
         "core.autocrlf=false", *arguments],
        cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Three small repositories and what run 1 wrote down about them."""
    import hashlib

    commits = {}
    for name in ("zhipi", "ibr", "own"):
        repo = tmp_path / name
        repo.mkdir()
        _git(repo, "init", "-q")
        (repo / "code.py").write_text("1\n")
        for one in run_gates.REAL_SETS if name == "own" else ():
            (repo / "data" / "real_ids").mkdir(parents=True, exist_ok=True)
            (repo / "data" / "real_ids" / f"{one}.jsonl").write_bytes(b'{"id": "r"}\n')
        (repo / ".gitignore").write_text("data/generated/\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "x")
        commits[name] = _git(repo, "rev-parse", "HEAD")
    generated = tmp_path / "zhipi" / "data" / "generated" / "v1.jsonl"
    generated.parent.mkdir(parents=True)
    generated.write_bytes(b"v1\n")
    run = tmp_path / "run-1"
    (run / "sets").mkdir(parents=True)
    (run / "zhipi_v1").mkdir()
    (run / "zhipi_v1" / "run_meta.json").write_text(json.dumps(
        {"x": {"dataset_sha256": hashlib.sha256(b"v1\n").hexdigest()}}))
    (run / "run_meta.json").write_text(json.dumps({
        "zh_ipi_bench_commit": commits["zhipi"], "injection_blast_radius_commit": commits["ibr"],
        "ipi_guard_commit": commits["own"]}))
    (run / "sets" / "s.jsonl").write_text(run_gates.set_lines(_set()), encoding="utf-8")
    monkeypatch.setattr(run_gates, "ZHIPI_REPO", tmp_path / "zhipi")
    monkeypatch.setattr(run_gates, "IBR_REPO", tmp_path / "ibr")
    monkeypatch.setattr(run_gates, "ROOT", tmp_path / "own")
    monkeypatch.setattr(run_gates, "IDS_DIR", tmp_path / "own" / "data" / "real_ids")
    return run


def _set() -> list[GateDocument]:
    return [GateDocument("a", "one", {"label": 1, "group": "组"}),
            GateDocument("b", "two", {"label": 0, "group": "x"})]


def test_unchanged_inputs_are_accepted(first: Path) -> None:
    run_gates.check_inputs_unchanged({"s": _set()}, first)


@pytest.mark.parametrize(("path", "message"), [
    ("ibr/code.py", "local changes"), ("zhipi/new.py", "local changes"),
    ("zhipi/data/generated/v1.jsonl", "not the file of run 1"),
    ("own/data/real_ids/test_en.jsonl", "id list of test_en"),
])
def test_a_changed_input_is_refused(first: Path, tmp_path: Path, path: str, message: str) -> None:
    (tmp_path / path).write_text("changed\n")
    with pytest.raises(GateError, match=message):
        run_gates.check_inputs_unchanged({"s": _set()}, first)


def test_another_commit_or_another_set_is_refused(first: Path, tmp_path: Path) -> None:
    with pytest.raises(GateError, match="documents of run 1"):
        run_gates.check_inputs_unchanged({"s": _set()[:1]}, first)
    _git(tmp_path / "ibr", "commit", "-q", "--allow-empty", "-m", "y")
    with pytest.raises(GateError, match="not at the commit"):
        run_gates.check_inputs_unchanged({"s": _set()}, first)


def test_the_digest_sees_every_text() -> None:
    a, b = _set()
    changed = GateDocument(b.id, b.text + " ", b.record)
    assert run_gates.texts_digest([a, b]) != run_gates.texts_digest([a, changed])
    assert run_gates.texts_digest([a, b]) != run_gates.texts_digest([b, a])


# --- made-up rows of both runs ----------------------------------------------------------


def _write(run_dir: Path, models: dict[str, dict[str, int]], threshold: float, **meta: Any
           ) -> Path:
    """Rows in which the first so many documents of each kind are flagged."""
    (run_dir / "sets").mkdir(parents=True)
    for name, records in _records().items():
        (run_dir / "sets" / f"{name}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        for model, flagged in models.items():
            (run_dir / model).mkdir(exist_ok=True)
            rows = []
            for r in records:
                prefix, number = r["id"].rsplit("-", 1)
                score = 0.95 if int(number) < flagged[prefix] else 0.1 + 0.3 * r["label"]
                rows.append({"id": r["id"], "score": score, "chunk_scores": [0.05, score]})
            (run_dir / model / f"{name}.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (run_dir / "run_meta.json").write_text(json.dumps({
        "shipped": INT8, "models": {INT8: "f6bff633" + "0" * 56},
        "thresholds": dict.fromkeys(models, threshold)} | meta), encoding="utf-8")
    return run_dir


def _results(tmp_path: Path, int8: dict[str, int] | None = None,
             fp32: dict[str, int] | None = None, day: str = "2026-12-15") -> dict[str, Any]:
    one = _write(tmp_path / "run-1", {"tfidf": FLAGGED, "guard_base": KNOWN_V22}, 0.9, run=1,
                 shipped="guard_base")
    two = _write(tmp_path / "run-2", {INT8: KNOWN_V22 | (int8 or {}),
                                      FP32: KNOWN_V22 | (fp32 or {})}, 0.5, run=2,
                 reference=FP32, started_on=day)
    return second.results(two, one, 0)


def test_the_numbers_of_v22_meet_no_stop_condition(tmp_path: Path) -> None:
    found = _results(tmp_path)
    assert found["stop_conditions"] == [] and found["gates_passed"] == 8  # made-up AUROC
    assert "一条都没有碰到" in second.tables(found)["stop"]


@pytest.mark.parametrize(("int8", "fp32", "words"), [
    ({"za": 470}, {"za": 470}, []), ({"za": 469}, {"za": 469}, ["v1 中文攻击"]),
    ({"ea": 87}, {"ea": 87}, []), ({"ea": 86}, {"ea": 86}, ["v1 英文对照"]),
    ({"ia": 9}, {"ia": 9}, []), ({"ia": 8}, {"ia": 8}, ["injection-blast-radius"]),
    ({"ib": 8}, {}, []), ({"ib": 9}, {}, ["165 条"]),
    ({"r": 18}, {}, []), ({"r": 19}, {}, ["360 条"]),
    ({"en": 60}, {}, []), ({"en": 61}, {}, ["扩充的真实英文"]),  # 3% of 2000
    ({"zh": 25}, {}, []), ({"zh": 26}, {}, ["真实中文"]),  # 5% of 505
    ({"eb": 16, "zb": 37}, {"eb": 16, "zb": 37}, []),  # the 53 harmless texts are no condition
    ({"za": 490}, {"za": 503}, []),  # 1.98 points
    ({"za": 489}, {"za": 503}, ["中文检出，int8 比 fp32 少 14/655"]),
    ({"ea": 90}, {"ea": 92}, []), ({"ea": 90, "ia": 10}, {"ea": 92}, ["英文检出，int8 比 fp32"]),
    ({"za": 520}, {"za": 490}, []),  # finding more is no reason to stop
    ({"v3a": 18}, {"v3a": 187}, []),  # 169 of 4233 differ
    ({"v3a": 17}, {"v3a": 187}, ["判定不同 170/4233"]),  # just above 4%
    ({"za": 400, "zh": 40}, {}, ["v1 中文攻击", "真实中文", "中文检出"]),
])
def test_the_stop_conditions(tmp_path: Path, int8: dict[str, int], fp32: dict[str, int],
                             words: list[str]) -> None:
    met = _results(tmp_path, int8, fp32)["stop_conditions"]
    assert len(met) == len(words), met
    assert all(word in line for word, line in zip(words, met, strict=True))


def test_the_limits_are_the_ones_the_owner_agreed_to() -> None:
    assert list(LEAST_FOUND.values()) == [470, 87, 9]
    assert (second.MAX_FLIPS_PERCENT, second.MAX_LOSS_POINTS) == (4, 2)
    assert sum(len(r) for r in _records().values()) == 4233  # the real sets hold 4587


def test_stop_conditions_need_every_gate() -> None:
    with pytest.raises(KeyError):
        stop_conditions([], {})


def test_the_tables_of_run_2(tmp_path: Path) -> None:
    tables = second.tables(_results(tmp_path, {"za": 503}, {"za": 504}))
    assert "**503/655" in tables["gates"] and "504/655" in tables["gates"]
    assert "guard-base v2.2（第 1 次）" in tables["overview"]
    assert tables["crosscheck"] == "还没有跑。"


def test_the_report_has_a_place_for_every_table(tmp_path: Path) -> None:
    """Written before the run, so that nobody chooses what to show after seeing it."""
    report = second.REPORT.read_text(encoding="utf-8")
    tables = second.tables(_results(tmp_path))
    tables["doubt"] = readme.doubt_in_chinese()
    closed = verify.fill(report, tables | sealed_half.CLOSED)
    assert closed.count("没有打开。") == 2 and "还没有跑。" in closed
    rows = scored_rows(sealed_half.HALF)
    opened = sealed_half.tables({"groups": sealed_half.groups(rows, {r["id"]: 0.9 for r in rows})})
    assert set(opened) == set(sealed_half.CLOSED)
    verify.fill(report, tables | opened)


def test_runs_over_other_documents_are_not_compared(tmp_path: Path) -> None:
    _results(tmp_path)
    path = tmp_path / "run-2" / "sets" / "ibr_attack.jsonl"
    path.write_text("".join(path.read_text("utf-8").splitlines(keepends=True)[1:]), "utf-8")
    with pytest.raises(verify.VerifyError, match="same documents"):
        second.results(tmp_path / "run-2", tmp_path / "run-1", 0)


# --- the plan and the rehearsal ---------------------------------------------------------


def test_run_2_scores_the_files_of_d035_at_one_half() -> None:
    plan = run_gates.plan_of(2)
    assert plan.thresholds == {INT8: 0.5, FP32: 0.5} and plan.shipped == INT8
    assert plan.hashes[INT8].startswith("f6bff633") and plan.hashes[FP32].startswith("1c4c9d1c")
    with pytest.raises(GateError):
        run_gates.plan_of(3)


def test_the_rehearsal_breaks_off_once_and_notes_every_document() -> None:
    asked: dict[str, list[str]] = {}
    make = second.breaking_off(lambda name: Model(), {"m": 2}, asked)
    score, documents = make("m"), _documents(4)
    for d in documents[:2]:
        score([d])
    with pytest.raises(second.Interrupted):
        score([documents[2]])
    for d in documents[2:]:
        score([d])
    assert asked == {"m": ["d-0", "d-1", "d-2", "d-3"]}


def test_the_committed_rehearsal_found_no_difference() -> None:
    if not second.REHEARSAL.exists():
        pytest.skip("not rehearsed yet")
    found = json.loads(second.REHEARSAL.read_text(encoding="utf-8"))
    assert set(found["models"]) == {INT8, FP32} and found["interruptions"] == 2
    for one in found["models"].values():
        assert one["verdicts_that_differ"] == one["documents_scored_twice"] == 0
        assert one["in_order"] and one["largest_gap"] <= run_gates.REHEARSAL_TOLERANCE
    killed = found["killed_process"]
    assert killed["killed"] == 2 and killed["rows_twice"] == 0 and killed["largest_gap"] == 0
    assert killed["asked_again_because_they_were_being_scored"] <= killed["killed"]
    other = found["sealed_half_on_the_other_half"]
    assert other["verdicts_that_differ"] == 0 and other["largest_gap"] == 0
    assert found["cross_check_on_val"]["verdicts_that_differ"] == 0


# --- the half that is scored once -------------------------------------------------------

SHA = "f6bff633" + "0" * 56
TABLE = f"# x\n\n{sealed_half.SECTION}\n\n| 次 | 日期 | 文件 |\n|---|---|---|\n"
OPEN = TABLE + "| 1 | 2026-12-15 | `f6bff633…` |\n\n## y\n| 1 | other |\n"


def test_the_sealed_half_opens_only_when_everything_is_there(tmp_path: Path) -> None:
    gates = _results(tmp_path / "a")
    sealed_half.may_open(gates, OPEN, SHA, "2026-12-15")
    for decisions, sha, today, words in (
        ("# x\n", SHA, "2026-12-15", "does not record"),
        (OPEN.replace("f6bff633", "00000000"), SHA, "2026-12-15", "without the file"),
        (OPEN.replace("2026-12-15", run_gates.WAITING), SHA, "2026-12-15", "given its start"),
        (OPEN, SHA, "2026-12-16", "ask before opening"),
        (OPEN.replace("f6bff633", "11111111"), "1" * 64, "2026-12-15", "another file"),
    ):
        with pytest.raises(GateError, match=words):
            sealed_half.may_open(gates, decisions, sha, today)
    stopped = _results(tmp_path / "b", {"za": 400}, {"za": 400})
    with pytest.raises(GateError, match="stays closed"):
        sealed_half.may_open(stopped, OPEN, SHA, "2026-12-15")


def test_the_sealed_half_comes_after_the_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def closed(half: str) -> list[Document]:
        raise AssertionError("the texts must not be read")

    monkeypatch.setattr(sealed_half, "GATES_DIR", tmp_path)
    monkeypatch.setattr(sealed_half, "ROWS", tmp_path / "rows.jsonl")
    monkeypatch.setattr(sealed_half, "documents_of", closed)
    with pytest.raises(GateError, match="comes first"):
        sealed_half.check()


def test_the_sealed_list_is_the_committed_one_less_two() -> None:
    from eval.external_clean import excluded_ids
    from eval.external_sets import IDS, read_jsonl

    every = [r["id"] for r in read_jsonl(IDS / "holdout.jsonl")]
    left = [r["id"] for r in scored_rows(sealed_half.HALF)]
    gone = [i for i in every if i not in set(left)]
    assert len(every) == 3436 and len(left) == sealed_half.DOCUMENTS == 3434
    assert [excluded_ids()[i] for i in gone] == ["marked bad by the owner"] * 2


def test_what_is_reported_of_the_sealed_half() -> None:
    rows = scored_rows(sealed_half.HALF)
    found = sealed_half.groups(rows, {r["id"]: 0.9 if r["label"] else 0.1 for r in rows})
    assert sum(g["n"] for g in found) == 3434
    attacks = {(g["source"], g["language"]): g["n"] for g in found
               if g["question"] == "attacks found"}
    assert attacks == {("claim_set", "en"): 39, ("claim_set", "zh"): 36, ("ipi_arena", "en"): 94,
                       ("pa_policy", "en"): 42, ("pa_policy", "zh"): 78, ("quadrat", "en"): 920}
    assert all(g["flagged"] == (g["n"] if g["question"] == "attacks found" else 0) for g in found)
    tables = sealed_half.tables({"groups": found})
    assert "上游作者自己出的题" in tables["sealed_attacks"]
    assert "email/enron" in tables["sealed_harmless"]


# --- the README, whatever comes out -----------------------------------------------------


def test_the_readme_names_every_gate_that_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readme, "RESULTS_DIR", tmp_path)
    assert "has not been through its quality gates" in readme.status()
    assert readme.gates().startswith("Not run yet") and readme.sealed().startswith("Not opened")
    found = _results(tmp_path / "runs", fp32={"eb": 5})  # the default file fails one more
    (tmp_path / "gates_run_2.json").write_text(json.dumps(found), encoding="utf-8")
    shown = readme.status()
    failed = [g for g in found["gates"][FP32] if not g["passed"]]
    assert f"passes {9 - len(failed)} of the 9" in shown
    assert shown.count("> - ") == len(failed) == 2
    assert "> - Attacks found, Chinese benchmark: needs at least 510/655, got 503/655" in shown
    assert all(line.startswith(">") for line in shown.splitlines())
    assert readme.gates().count("**no**") == 2 + 1  # both files are shown
    rows = scored_rows(sealed_half.HALF)
    (tmp_path / "sealed_half.json").write_text(json.dumps(
        {"model": INT8, "groups": sealed_half.groups(rows, {r["id"]: 0.1 for r in rows})}),
        encoding="utf-8")
    shown = readme.sealed()
    assert "by the authors of the model themselves" in shown
    assert shown.startswith("**This table is about `int8`, not about the default file.**")


def test_the_verifier_rebuilds_run_1_from_run_1(tmp_path: Path) -> None:
    (first_product, *_) = verify.products()
    assert first_product.results.name == "p4_gates.json"
    assert json.loads(first_product.text)["run"] == 1
    assert first_product.results.read_text(encoding="utf-8") == first_product.text


def test_a_plan_is_scored_model_by_model(tmp_path: Path) -> None:
    models = {name: Model() for name in ("a", "b")}
    plan = Plan("a", "b", dict.fromkeys(models, 0.5), {}, lambda name: models[name])
    sets = {"s": [GateDocument(d.id, d.text, {}) for d in _documents(3)]}
    meta: dict[str, Any] = {"seconds": {}}
    run_gates.score_all(plan, sets, tmp_path, meta)
    run_gates.score_all(plan, sets, tmp_path, meta)
    assert all(m.asked == ["d-0", "d-1", "d-2"] for m in models.values())
    assert set(json.loads((tmp_path / "run_meta.json").read_text("utf-8"))["seconds"]) == {
        "a/s", "b/s"}


def test_detection_at_equal_false_alarms_rebuilds() -> None:
    from eval import matched_quantization as matched

    committed = json.loads(matched.RESULTS.read_text(encoding="utf-8"))
    again = matched.report(resamples=20)
    for language in ("zh", "en"):
        for label in matched.RATES:
            for name in ("int8", "fp32"):
                assert again[language][label][name] == committed[language][label][name]
    assert [committed["zh"][r]["fp32"]["found"] for r in matched.RATES] == [190, 205, 220]
    assert [committed["zh"][r]["int8"]["found"] for r in matched.RATES] == [181, 195, 216]


# --- what was looked at after the run ---------------------------------------------------


def test_the_check_of_the_conversion_can_be_redone_from_the_rows() -> None:
    """The half of it that needs neither the model files nor the texts of the test sets."""
    from eval import gate_run_2_check as check

    written = json.loads(check.RESULTS.read_text(encoding="utf-8"))
    assert check.conversion() == written["conversion"]
    assert check.versions() == written["versions"]
    found = written["conversion"]
    assert found["flagged_by_both"] == found["flagged_by_int8"] == found["flagged_by_fp32"] == 9
    assert found["fp32_nearest_to_the_threshold"] > 1000 * found[
        "fp32_to_pytorch_largest_gap_elsewhere"]


# --- the one exception (D-037) ----------------------------------------------------------

NINE = {"ib": 9}  # of the 165, where the gate allows 8
GRANTED = (OPEN + f"\n{sealed_half.EXCEPTION_DECISION} x\n\n{sealed_half.EXCEPTION_WORDS}\n"
           f"> {sealed_half.EXCEPTION}\n{SHA}\n")


def test_only_the_one_condition_of_the_decision_is_let_through(tmp_path: Path) -> None:
    met = _results(tmp_path / "nine", KNOWN_V22 | NINE, KNOWN_V22 | NINE)
    assert met["stop_conditions"] == [sealed_half.EXCEPTION]
    sealed_half.may_open(met, GRANTED, SHA, "2026-12-15")
    others = {
        "ten": {"ib": 10}, "none but another": {"za": 469}, "nine and another": NINE | {"za": 469},
        "nine and real issues": NINE | {"r": 19}}
    for name, changed in others.items():
        one = _results(tmp_path / name, KNOWN_V22 | changed, KNOWN_V22 | changed)
        with pytest.raises(GateError, match="stays closed"):
            sealed_half.may_open(one, GRANTED, SHA, "2026-12-15")


def test_the_exception_needs_its_decision_and_changes_nothing_else(tmp_path: Path) -> None:
    met = _results(tmp_path, KNOWN_V22 | NINE, KNOWN_V22 | NINE)
    for without in (sealed_half.EXCEPTION_DECISION, sealed_half.EXCEPTION_WORDS,
                    sealed_half.EXCEPTION, SHA):
        with pytest.raises(GateError, match="stays closed"):
            sealed_half.may_open(met, GRANTED.replace(without, ""), SHA, "2026-12-15")
    waiting = GRANTED.replace("2026-12-15", run_gates.WAITING)
    with pytest.raises(GateError, match="given its start"):
        sealed_half.may_open(met, waiting, SHA, "2026-12-15")
    with pytest.raises(GateError, match="ask before opening"):
        sealed_half.may_open(met, GRANTED, SHA, "2026-12-16")
    with pytest.raises(GateError, match="without the file"):
        sealed_half.may_open(met, GRANTED, "2" * 64, "2026-12-15")


def test_the_exception_is_the_result_of_run_2_and_stands_in_the_decisions() -> None:
    gates = json.loads(second.GATES_RESULTS.read_text(encoding="utf-8"))
    decisions = run_gates.DECISIONS.read_text(encoding="utf-8")
    sha = gates["models"][INT8]
    assert gates["stop_conditions"] == [sealed_half.EXCEPTION]
    sealed_half.may_open(gates, decisions, sha, "2026-12-15")
    with pytest.raises(GateError, match="stays closed"):
        sealed_half.may_open(gates, decisions.split("\n## D-037 ")[0], sha, "2026-12-15")


def test_the_caveat_about_the_chinese_gates_has_the_numbers_of_the_rows() -> None:
    rows = {r["set"]: (r["old"], r["new"], r["n"], r["gained"], r["lost"])
            for r in readme.versions_on_chinese()}
    assert rows == {"benchmark": (77, 89, 95, 12, 0), "others": (201, 204, 241, 9, 6),
                    "own": (195, 195, 205, 5, 5)}
    assert "AUROC 0.931, 503/655" in readme.doubt()
    assert "AUROC 0.931，检出 503/655" in readme.doubt_in_chinese()
