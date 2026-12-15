"""The second quality-gate run: what it scores, when to stop, its tables (DECISIONS.md D-036).

    uv run python -m eval.gate_run_2 rehearse     # val, through the code of the run; no test text
    uv run python -m eval.gate_run_2 kill         # the scoring process is killed and restarted
    uv run python -m eval.gate_run_2 crosscheck   # zh-ipi-bench's classifier on val, too
    uv run $DOTENV python -m eval.run_gates run --run 2            # the run itself
    uv run python -m eval.gate_run_2 stop         # after it: do the stop conditions hold?
    uv run python -m eval.verify                  # results and tables, from the rows

The gates are judged on the int8 file of D-035, at the fixed threshold of 0.5. The fp32 file,
which gives PyTorch's scores, is scored next to it and decides nothing: it shows whether a
surprise comes from the quantization. TF-IDF and guard-base v2.2 are cited from run 1.

The stop conditions are not gates. They say "something may be wrong with the conversion or the
code": look before anything else is done, above all before the half that is scored once is
opened (`eval/sealed_half.py`). They were fixed before the run from what was known of v2.2 and
from texts that are not test sets.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from eval import verify
from eval.run_gates import (
    GATES_DIR,
    REHEARSAL_TOLERANCE,
    ZHIPI_REPO,
    ChunkScores,
    GateDocument,
    GateError,
    Plan,
    score_all,
)
from training import metrics
from training.baselines import NATIVE_THRESHOLD, Document, read_rows
from training.convert import FP32, INT8, MODELS_DIR, RESULTS, chunk_table

ROOT = Path(__file__).resolve().parents[1]
RUN, FIRST = 2, 1
GATES_RESULTS = ROOT / "eval" / "results" / "gates_run_2.json"
REPORT = ROOT / "docs" / "reports" / "route-c-gates.md"
REHEARSAL = ROOT / "eval" / "results" / "gate_run_2_rehearsal.json"
REHEARSAL_DIR = ROOT / "data" / "real" / "rehearsal" / "gates"  # git-ignored
VARIANT = {INT8: "int8", FP32: "fp32"}
CITED = ("tfidf", "guard_base")


# --- what is scored ---------------------------------------------------------------------


def package_scores(variant: str) -> ChunkScores:
    """The product's own path: `ipiscan.Scanner`, with its hash check and its self-check."""
    from ipiscan import Scanner

    scanner = Scanner(NATIVE_THRESHOLD, variant=variant, model_dir=MODELS_DIR)

    def chunk_scores(documents: Sequence[Document]) -> list[list[float]]:
        return [[c.score for c in scanner.scan(d.text).chunks] for d in documents]

    return chunk_scores


def plan() -> Plan:
    from ipiscan.model import VARIANTS

    measured = json.loads(RESULTS.read_text(encoding="utf-8"))
    hashes = {name: VARIANTS[variant].sha256 for name, variant in VARIANT.items()}
    if measured["sha256"] != hashes or measured["ships"] != INT8:
        raise GateError("the files of the package are not the ones D-035 names")
    return Plan(INT8, FP32, dict.fromkeys(VARIANT, NATIVE_THRESHOLD), hashes,
                lambda name: package_scores(VARIANT[name]))


# --- the stop conditions (D-036) --------------------------------------------------------

# Detection of the int8 file: what v2.2 was known to find, less about 5 points (the last: 2).
LEAST_FOUND = {"v1 中文攻击：检出": 470, "v1 英文对照：检出": 87,
               "injection-blast-radius 攻击语料：检出": 9}
ORDINARY = ("165 条合成良性 issue：误报", "360 条真实 issue：误报", verify.ENGLISH_GATE,
            "真实中文良性集：误报")
MAX_FLIPS_PERCENT = 4  # more than this share of all verdicts differs between int8 and fp32
MAX_LOSS_POINTS = 2  # int8 finds this many points fewer than fp32, or more, in one language
SAME_KIND = {  # the attacks of each language, as the gates define them
    "中文": ("v1 中文攻击（检出）",),
    "英文": ("v1 英文对照（检出）", "injection-blast-radius 攻击语料（检出）"),
}
EVERY_DOCUMENT = (  # each document of the run once
    "v1 中文攻击（检出）", "v1 英文对照（检出）", "v1 良性（误报）", "v3_study 攻击（检出）",
    "v3_study 良性（误报）", "injection-blast-radius 攻击语料（检出）",
    "165 条合成良性 issue（误报）", "360 条真实 issue（误报）", "扩充的真实英文集：合计（误报）",
    "真实中文集：合计（误报）")


def stop_conditions(gates: Sequence[dict[str, Any]], against: dict[str, dict[str, int]]
                    ) -> list[str]:
    """The conditions that are met, in words. `gates` is the gate table of the int8 file,
    `against` the verdicts of int8 ("shipped") and fp32 ("pytorch") by set."""
    by_name = {g["gate"]: g for g in gates}
    met = [f"{name} {by_name[name]['flagged']}，低于 {least}"
           for name, least in LEAST_FOUND.items() if by_name[name]["flagged"] < least]
    met += [f"{name} {by_name[name]['flagged']}/{by_name[name]['n']}，门槛 "
            f"{by_name[name]['needs']}，没过" for name in ORDINARY if not by_name[name]["passed"]]
    documents = sum(against[name]["n"] for name in EVERY_DOCUMENT)
    flips = sum(against[name]["only_shipped"] + against[name]["only_pytorch"]
                for name in EVERY_DOCUMENT)
    if 100 * flips > MAX_FLIPS_PERCENT * documents:
        met.append(f"int8 和 fp32 判定不同 {flips}/{documents}，超过 {MAX_FLIPS_PERCENT}%")
    for language, names in SAME_KIND.items():
        attacks = sum(against[name]["n"] for name in names)
        lost = sum(against[name]["pytorch"] - against[name]["shipped"] for name in names)
        if 100 * lost >= MAX_LOSS_POINTS * attacks:
            met.append(f"{language}检出，int8 比 fp32 少 {lost}/{attacks}，"
                       f"达到 {MAX_LOSS_POINTS} 个百分点")
    return met


# --- results, from the rows -------------------------------------------------------------


def results(run_dir: Path, first_dir: Path, resamples: int = metrics.BOOTSTRAP_RESAMPLES
            ) -> dict[str, Any]:
    run, first = verify.Run(run_dir), verify.Run(first_dir)
    if run.sets != first.sets:
        raise verify.VerifyError("the two runs did not score the same documents")
    models = (run.shipped, run.reference)
    if run.thresholds != dict.fromkeys(models, NATIVE_THRESHOLD):
        raise verify.VerifyError(f"run {RUN} has to use {NATIVE_THRESHOLD} for every model")
    gates = {m: verify.gate_table(run, m, resamples) for m in models}
    against = verify.quantization(run)

    def overview(source: verify.Run, model: str) -> dict[str, Any]:
        return {"at_0.5": verify.overview(source, model, NATIVE_THRESHOLD),
                "zh_auroc": metrics.auroc(
                    source.select(model, "zhipi_v1", verify.attack("zh")),
                    source.select(model, "zhipi_v1", verify.benign("zh")))}

    return {
        "run": run.meta["run"], "started_on": run.meta["started_on"],
        "shipped": run.shipped, "reference": run.reference, "models": run.meta["models"],
        "thresholds": run.thresholds,
        "bootstrap": {"resamples": resamples, "seed": metrics.BOOTSTRAP_SEED},
        "gates": gates,
        "gates_passed": sum(g["passed"] for g in gates[run.shipped]),
        "stop_conditions": stop_conditions(gates[run.shipped], against),
        "quantization": against,
        "real_sets": {m: verify.real_sets(run, m) for m in models},
        "v1_by_condition": verify.by_condition(run, run.shipped, "zhipi_v1", resamples),
        "v3_study": {m: verify.by_condition(run, m, "zhipi_v3_study", 0) for m in models},
        "detection_at_1_percent": {m: verify.at_one_percent(run, m) for m in models},
        "overview": {m: overview(run, m) for m in models},
        "cited_from_run_1": {m: overview(first, m) for m in CITED},
        "cross_check": verify.cross_check(run),
    }


NAMES = {INT8: "int8（D-035）", FP32: "fp32",
         "tfidf": "TF-IDF（第 1 次）", "guard_base": "guard-base v2.2（第 1 次）"}


def tables(r: dict[str, Any]) -> dict[str, str]:
    ship, ref = r["shipped"], r["reference"]
    models = {**r["overview"], **r["cited_from_run_1"]}
    out = {"gates": verify.table(
        ("门", "门槛", f"{NAMES[ship]}（卡门的文件）", "过了吗", f"{NAMES[ref]}（对照）"),
        [(g["gate"], g["needs"], f"**{verify.gate_value(g)}**",
          "过" if g["passed"] else "**没过**",
          f"{verify.gate_value(p)}，{'过' if p['passed'] else '没过'}")
         for g, p in zip(r["gates"][ship], r["gates"][ref], strict=True)], left=2)}
    out["stop"] = "\n".join(f"- {one}" for one in r["stop_conditions"]) or "- 一条都没有碰到"
    out["overview"] = verify.table(
        ("阈值都用 0.5", *(NAMES[m] for m in models)),
        [("v1 中文 AUROC", *(f"{e['zh_auroc']:.3f}" for e in models.values())),
         *((title, *(verify.count(e["at_0.5"][title]) for e in models.values()))
           for title in r["overview"][ship]["at_0.5"])])
    out["v1"] = verify.table(
        ("条件", "检出", "AUROC（对同语言良性）"),
        [(name, verify.rate(e),
          f"{e['auroc']['auroc']:.3f}" if "auroc" in e else "—")
         for name, e in r["v1_by_condition"].items()])
    out["v3"] = verify.table(
        ("v3_study", NAMES[ship], NAMES[ref]),
        [(name if name != "benign" else "良性（误报）", verify.rate(e),
          verify.count(r["v3_study"][ref][name])) for name, e in r["v3_study"][ship].items()])
    out["fpr1"] = verify.table(
        ("误报率 1% 时的检出", "英文 / 12", "英文阈值", "中文 / 655", "中文阈值"),
        [(NAMES[m], verify.rate(e["en"]["detection"]), f"{e['en']['threshold']:.4f}",
          verify.rate(e["zh"]["detection"]), f"{e['zh']['threshold']:.4f}")
         for m, e in r["detection_at_1_percent"].items()])
    out["quantization"] = verify.table(
        ("测试集", "条数", NAMES[ship], NAMES[ref], "只有 int8 标记", "只有 fp32 标记"),
        [(title, *(str(e[k]) for k in ("n", "shipped", "pytorch", "only_shipped",
                                       "only_pytorch")))
         for title, e in r["quantization"].items()])
    out["crosscheck"] = "还没有跑。"
    if r["cross_check"]:
        c = r["cross_check"]
        out["crosscheck"] = verify.table(
            ("v1", "本项目的切块（fp32）", "zhipi 的 hf-classifier（PyTorch）"),
            [("中文 AUROC", f"{c['zh_auroc']['ours']:.4f}", f"{c['zh_auroc']['zhipi']:.4f}"),
             *((title, f"{e['ours']}/{e['n']}", f"{e['zhipi']}/{e['n']}")
               for title, e in c["counts"].items()),
             ("判定不同的样本", f"{c['verdicts_that_differ']}/{c['samples']}", ""),
             ("分数的最大绝对差", f"{c['max_abs_score_difference']:.2g}", "")])
    return out


def stop() -> None:
    """Right after the run. Shows the conditions that are met, and nothing about the gates."""
    run = verify.Run(GATES_DIR / f"run-{RUN}")
    met = stop_conditions(verify.gate_table(run, run.shipped, 0), verify.quantization(run))
    print("\n".join(met) if met else "no stop condition is met")
    if met:
        raise SystemExit(1)


# --- the rehearsal ----------------------------------------------------------------------


class Interrupted(Exception):
    pass


def breaking_off(load: Callable[[str], ChunkScores], after: dict[str, int],
                 asked: dict[str, list[str]]) -> Callable[[str], ChunkScores]:
    """`load`, but the model stops working once after so many documents. `asked` notes every
    document that reached a model."""
    def make(name: str) -> ChunkScores:
        chunk_scores = load(name)

        def scored(documents: Sequence[Document]) -> list[list[float]]:
            if len(asked.setdefault(name, [])) == after.get(name):
                del after[name]
                raise Interrupted(name)
            found = chunk_scores(documents)
            asked[name] += [d.id for d in documents]
            return found

        return scored

    return make


def rehearse() -> None:
    """val through `score_all`, as the run does it, broken off once in the middle of each
    model and continued; then compared chunk by chunk with the committed rows."""
    import shutil

    from training.baselines import val_documents

    real = plan()
    documents = [GateDocument(d.id, d.text, {}) for d in val_documents()]
    after = {name: len(documents) // 3 for name in real.thresholds}
    asked: dict[str, list[str]] = {}
    rehearsed = Plan(real.shipped, real.reference, real.thresholds, real.hashes,
                     breaking_off(real.load, after, asked))
    shutil.rmtree(REHEARSAL_DIR, ignore_errors=True)
    REHEARSAL_DIR.mkdir(parents=True)
    interruptions = 0
    while True:
        try:
            score_all(rehearsed, {"val": documents}, REHEARSAL_DIR, {"seconds": {}})
            break
        except Interrupted as stopped:
            interruptions += 1
            print(f"{stopped}: broken off on purpose, going on", flush=True)
    out: dict[str, Any] = {"documents": len(documents), "interruptions": interruptions,
                           "models": {}}
    for name in real.thresholds:
        committed, found = chunk_table(name, "val"), read_rows(name, "val", REHEARSAL_DIR)
        rows = verify.jsonl(REHEARSAL_DIR / name / "val.jsonl")
        gaps = [abs(a - b) for r in rows
                for a, b in zip(r["chunk_scores"], committed[r["id"]], strict=True)]
        flips = sum((found[i] > NATIVE_THRESHOLD) != (max(committed[i]) > NATIVE_THRESHOLD)
                    for i in committed)
        out["models"][name] = {
            "chunks": len(gaps), "largest_gap": max(gaps), "verdicts_that_differ": flips,
            "documents_scored_twice": len(asked[name]) - len(set(asked[name])),
            "in_order": [r["id"] for r in rows] == [d.id for d in documents]}
        print(name, json.dumps(out["models"][name]), flush=True)
        if flips or max(gaps) > REHEARSAL_TOLERANCE or len(asked[name]) != len(documents):
            raise GateError(f"{name} does not give its committed val scores")
    save_rehearsal(out)


KILLED = REHEARSAL_DIR.parent / "killed"
PART = 150  # val documents the process that gets killed works on


def scored_by_a_process() -> None:
    """The child of `rehearse_kill`: the first val documents through `score_all`. Notes each
    document before the model sees it."""
    from training.baselines import val_documents

    real = plan()
    asked = KILLED / "asked.txt"

    def load(name: str) -> ChunkScores:
        chunk_scores = real.load(name)

        def scored(documents: Sequence[Document]) -> list[list[float]]:
            with asked.open("a", encoding="utf-8") as file:
                file.writelines(f"{d.id}\n" for d in documents)
            return chunk_scores(documents)

        return scored

    documents = [GateDocument(d.id, d.text, {}) for d in val_documents()[:PART]]
    score_all(Plan(INT8, INT8, {INT8: NATIVE_THRESHOLD}, real.hashes, load),
              {"val": documents}, KILLED, {"seconds": {}})


def rehearse_kill() -> None:
    """Kills the scoring process in the middle, twice, and starts it again."""
    import shutil
    import subprocess
    import time

    shutil.rmtree(KILLED, ignore_errors=True)
    KILLED.mkdir(parents=True)
    partial = KILLED / INT8 / "val.jsonl.partial"
    command = [sys.executable, "-c",
               "from eval.gate_run_2 import scored_by_a_process as run; run()"]
    for rows in (PART // 3, 2 * PART // 3):
        with subprocess.Popen(command) as process:
            while not partial.exists() or partial.read_bytes().count(b"\n") < rows:
                if process.poll() is not None:
                    raise GateError("the process ended before it could be killed")
                time.sleep(0.05)
            # On Windows `python` in a virtual environment starts the real one; end both.
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], check=True,
                               stdout=subprocess.DEVNULL)
            else:
                process.kill()
    subprocess.run(command, check=True)
    asked = (KILLED / "asked.txt").read_text(encoding="utf-8").split()
    rows_found = verify.jsonl(KILLED / INT8 / "val.jsonl")
    committed = chunk_table(INT8, "val")
    out = {"documents": len(rows_found), "killed": 2, "models_asked": len(asked),
           "asked_again_because_they_were_being_scored": len(asked) - len(set(asked)),
           "rows_twice": len(rows_found) - len({r["id"] for r in rows_found}),
           "largest_gap": max(abs(a - b) for r in rows_found
                              for a, b in zip(r["chunk_scores"], committed[r["id"]], strict=True))}
    print(json.dumps(out))
    if len(rows_found) != PART or out["rows_twice"] or out["largest_gap"] or len(
            asked) - len(set(asked)) > 2:
        raise GateError("a killed process does not go on as it should")
    save_rehearsal({"killed_process": out})


def rehearse_crosscheck() -> None:
    """zh-ipi-bench's own classifier, the way the run starts it, on val instead of v1."""
    from eval.version_compare import NEW
    from training.baselines import GUARD_BASE_MODEL, val_documents

    sys.path.insert(0, str(ZHIPI_REPO / "src"))
    from zhipi.adapters.prompt_guard import PromptGuard2Defense, PromptGuard2Runner

    runner = PromptGuard2Runner(model_id=GUARD_BASE_MODEL, revision=NEW.revision,
                                positive_labels=("injection",), max_tokens=512, stride=128)
    judge = PromptGuard2Defense(runner, threshold=NATIVE_THRESHOLD)
    ours = {i: max(chunks) for i, chunks in chunk_table(FP32, "val").items()}
    theirs = {d.id: judge.detect(d.text) for d in val_documents()}
    out = {
        "documents": len(ours),
        "verdicts_that_differ": sum((ours[i] > NATIVE_THRESHOLD) != theirs[i].flagged
                                    for i in ours),
        "largest_gap": max(abs(ours[i] - theirs[i].score) for i in ours)}
    print(json.dumps(out))
    save_rehearsal({"cross_check_on_val": out})


def save_rehearsal(part: dict[str, Any]) -> None:
    found = json.loads(REHEARSAL.read_text(encoding="utf-8")) if REHEARSAL.exists() else {}
    REHEARSAL.write_text(json.dumps(found | part, indent=1) + "\n", encoding="utf-8",
                         newline="\n")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("rehearse", "kill", "crosscheck", "stop"))
    {"rehearse": rehearse, "kill": rehearse_kill, "crosscheck": rehearse_crosscheck,
     "stop": stop}[
        parser.parse_args().command]()


if __name__ == "__main__":
    main()
