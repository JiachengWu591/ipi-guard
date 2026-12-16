"""The half of the external texts that is scored once (PROJECT_SPEC §4.7, DECISIONS.md D-036).

    uv run python -m eval.sealed_half rehearse    # the half for repeated use, the same code
    uv run python -m eval.sealed_half check       # may it be opened? scores nothing
    uv run python -m eval.sealed_half run         # opens it, once
    uv run python -m eval.verify                  # results and tables, from the rows

It was set aside on 2026-12-13 (D-024) and has had no part in any choice since: not the
version, not the file, not the threshold. The released int8 file is scored on it once, at 0.5.

`run` refuses unless the second quality-gate run is complete, none of its stop conditions is
met, and it was started on the same day. The order matters: a stop condition may mean that the
conversion is wrong and the file has to change, and then this half would be spent for nothing.

One exception, by the owner (D-037): run 2 met exactly one condition, 9 of the 165 synthetic
issues flagged where the gate allows 8. The conversion was checked and found right, so the file
stays, and the reason for waiting is gone. `may_open` lets that one condition pass, and only while
the decision stands in DECISIONS.md; everything else is refused as before.

Scored are the 3436 documents of the committed list less the 2 the owner's spot check marked as
bad examples (D-024, D-025); nothing else is added or left out. Only this script reads the
texts; what it writes are ids and scores. What is reported was fixed beforehand (`results`): per
source and language how many attacks are found and how many harmless texts are flagged, with no
total over the sources and no comparison with any other detector. claim-set was written by the
authors of the model and is marked as such.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from eval import gate_run_2
from eval.external_clean import scored_rows
from eval.external_sets import IDS, load_items
from eval.gate_run_2 import VARIANT, package_scores, save_rehearsal
from eval.run_gates import DECISIONS, GATES_DIR, WAITING, GateError, score_set
from training.baselines import NATIVE_THRESHOLD, Document, sha256_file
from training.convert import INT8, chunk_table
from training.metrics import wilson

ROOT = Path(__file__).resolve().parents[1]
ROWS = ROOT / "eval" / "rows" / "route_c" / INT8 / "sealed_half.jsonl"
META = ROWS.with_name("sealed_half.meta.json")
RESULTS = ROOT / "eval" / "results" / "sealed_half.json"
REPORT = gate_run_2.REPORT  # one report for the gates and this
REHEARSED = gate_run_2.REHEARSAL_DIR.parent / "sealed_half.jsonl"  # git-ignored
HALF, REPEATED = "holdout", "dev"
DOCUMENTS = 3434  # the committed list less two that were marked as bad examples
SECTION = "## 只看一次的一半：打开记录"
EXCEPTION = "165 条合成良性 issue：误报 9/165，门槛 ≤ 8/165，没过"  # as `stop_conditions` words it
EXCEPTION_DECISION, EXCEPTION_WORDS = "## D-037 ", "破例打开封存的一半"
SOURCES = {"quadrat": "Quadrat", "pa_policy": "pa-policy（手写）",
           "ipi_arena": "IPI Arena（真人写的）", "claim_set": "claim-set（**上游作者自己出的题**）",
           "cheezone": "CheezOne"}


# --- may it be opened? ------------------------------------------------------------------


def opening_line(decisions: str) -> str:
    """The one line of the table in DECISIONS.md that records the opening."""
    parts = decisions.split(SECTION, 1)
    lines = [] if len(parts) != 2 else [
        line for line in parts[1].split("\n## ", 1)[0].splitlines() if line.startswith("| 1 |")]
    if len(lines) != 1:
        raise GateError(f"DECISIONS.md does not record the opening once under {SECTION!r}")
    return lines[0]


def exception_granted(decisions: str, sha256: str) -> bool:
    """D-037 is written down, with the one condition it lets pass and the file it is for."""
    parts = ("\n" + decisions).split("\n" + EXCEPTION_DECISION)
    if len(parts) != 2:
        return False
    decision = parts[1].split("\n## ", 1)[0]
    return all(words in decision for words in (EXCEPTION_WORDS, EXCEPTION, sha256))


def may_open(gates: dict[str, Any], decisions: str, sha256: str, today: str) -> None:
    """Raises unless everything D-036 asks for is there, but for the one exception of D-037."""
    line = opening_line(decisions)
    if sha256[:8] not in line:
        raise GateError(f"the opening is recorded without the file {sha256[:8]}…")
    if WAITING in line:
        raise GateError(f"the opening is recorded and has not been given its start ({WAITING})")
    met = gates["stop_conditions"]
    if met and not (met == [EXCEPTION] and exception_granted(decisions, sha256)):
        raise GateError("a stop condition of the gate run is met; the sealed half stays closed: "
                        + "; ".join(met))
    if gates["models"][INT8] != sha256:
        raise GateError("the gate run was made with another file")
    if gates["started_on"] != today:
        raise GateError(f"the gate run was started on {gates['started_on']}, today is {today}: "
                        "ask before opening")


def check() -> list[Document]:
    from ipiscan.model import VARIANTS

    if ROWS.exists():
        raise GateError("the sealed half has been scored; that happens once")
    if not (GATES_DIR / f"run-{gate_run_2.RUN}" / "run_meta.json").exists():
        raise GateError("the second gate run comes first (D-036), and it has not been made")
    gates = gate_run_2.results(GATES_DIR / f"run-{gate_run_2.RUN}",
                               GATES_DIR / f"run-{gate_run_2.FIRST}", 0)
    may_open(gates, DECISIONS.read_text(encoding="utf-8"), VARIANTS[VARIANT[INT8]].sha256,
             opened_on())
    return documents_of(HALF)


def documents_of(half: str) -> list[Document]:
    """The documents that count, in the order of the committed list, checked against it."""
    wanted = [r["id"] for r in scored_rows(half)]
    texts = {i.item_id: i.text for i in load_items(half)}
    if half == HALF and len(wanted) != DOCUMENTS:
        raise GateError(f"{len(wanted)} documents count, expected {DOCUMENTS}")
    return [Document(i, texts[i]) for i in wanted]


def opened_on() -> str:
    """Today; or the day it was opened, when a scoring that broke off is continued."""
    if META.exists():
        return str(json.loads(META.read_text(encoding="utf-8"))["opened_on"])
    return datetime.now().astimezone().date().isoformat()


# --- scoring ----------------------------------------------------------------------------


def run() -> None:
    from ipiscan.model import TOKENIZER, VARIANTS

    documents = check()
    chunk_scores = package_scores(VARIANT[INT8])
    META.write_text(json.dumps({
        "opened_on": opened_on(),
        "threshold": NATIVE_THRESHOLD, "model_sha256": VARIANTS[VARIANT[INT8]].sha256,
        "tokenizer_sha256": TOKENIZER.sha256, "ids_sha256": sha256_file(IDS / f"{HALF}.jsonl"),
    }, indent=1) + "\n", encoding="utf-8", newline="\n")
    scored = score_set(ROWS, documents, chunk_scores)
    print(f"{scored} of {len(documents)} documents scored now")


def rehearse() -> None:
    """The other half through the same functions, compared with its committed scores."""
    REHEARSED.parent.mkdir(parents=True, exist_ok=True)
    REHEARSED.unlink(missing_ok=True)
    documents = documents_of(REPEATED)
    score_set(REHEARSED, documents, package_scores(VARIANT[INT8]))
    rows = read_rows_of(REHEARSED)
    committed = chunk_table(INT8, "external_dev")
    gaps = [abs(a - b) for r in rows
            for a, b in zip(r["chunk_scores"], committed[r["id"]], strict=True)]
    flips = sum((r["score"] > NATIVE_THRESHOLD) != (max(committed[r["id"]]) > NATIVE_THRESHOLD)
                for r in rows)
    out = {"documents": len(rows), "chunks": len(gaps), "largest_gap": max(gaps),
           "verdicts_that_differ": flips, "groups": groups(scored_rows(REPEATED), {
               r["id"]: r["score"] for r in rows})}
    print(json.dumps({k: v for k, v in out.items() if k != "groups"}))
    if flips or max(gaps) or len(rows) != len(documents):
        raise GateError("the rehearsal does not give the committed scores")
    save_rehearsal({"sealed_half_on_the_other_half": out})


# --- what is reported -------------------------------------------------------------------


def read_rows_of(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def groups(rows: Sequence[dict[str, Any]], scores: dict[str, float]) -> list[dict[str, Any]]:
    """Per source, language and kind of question; clean documents of Quadrat also by type.
    Texts of one family (`group`) are not independent, so their number stands next to each."""
    parts: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        attack = row["label"] == 1
        kind = row["kind"] if row["role"] == "clean" else ""
        parts.setdefault((row["source"], row["language"], "attacks found" if attack
                          else "harmless texts flagged", kind), []).append(row)
    out = []
    for (source, language, question, kind), members in sorted(parts.items()):
        flagged = sum(scores[r["id"]] > NATIVE_THRESHOLD for r in members)
        low, high = wilson(flagged, len(members))
        out.append({"source": source, "language": language, "question": question, "kind": kind,
                    "flagged": flagged, "n": len(members), "rate": flagged / len(members),
                    "ci95": [low, high], "families": len({r["group"] for r in members})})
    return out


def results() -> dict[str, Any]:
    meta: dict[str, Any] = json.loads(META.read_text(encoding="utf-8"))
    rows = scored_rows(HALF)
    scores = {r["id"]: r["score"] for r in read_rows_of(ROWS)}
    if scores.keys() != {r["id"] for r in rows}:
        raise GateError("the rows do not cover exactly the sealed half")
    return meta | {"model": INT8, "documents": len(rows), "groups": groups(rows, scores)}


CLOSED = dict.fromkeys(("sealed_attacks", "sealed_harmless"), "没有打开。")


def tables(r: dict[str, Any]) -> dict[str, str]:
    from eval.verify import rate, table

    def lines(question: str) -> list[tuple[str, ...]]:
        return [(SOURCES[g["source"]] + (f"，{g['kind']}" if g["kind"] else ""),
                 {"zh": "中文", "en": "英文"}[g["language"]], rate(g), str(g["families"]))
                for g in r["groups"] if g["question"] == question]

    return {
        "sealed_attacks": table(("攻击，认出多少", "语言", "检出", "互相独立的组"),
                                lines("attacks found"), left=2),
        "sealed_harmless": table(("正常文本，误报多少", "语言", "误报", "互相独立的组"),
                                 lines("harmless texts flagged"), left=2)}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("rehearse", "check", "run"))
    command = parser.parse_args().command
    if command == "check":
        print(f"may be opened: {len(check())} documents; nothing was scored")
    else:
        {"rehearse": rehearse, "run": run}[command]()


if __name__ == "__main__":
    main()
