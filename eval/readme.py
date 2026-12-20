"""Every measured number in the README and the model card, from committed results.

    uv run python -m eval.verify            # fills the marked blocks of both
    uv run python -m eval.verify --check    # fails if one of them shows anything else

The card (release/model/README.md, the front page of the model repository) takes its tables from
the same functions. What differs before and after the release hangs on `released`: whether the
package names a repository to fetch its model from, and has a final version number.

The blocks are English, like the README. Numbers from the test sets come only from the recorded
quality-gate runs (PROJECT_SPEC §4): the first in the history of the project, the second, of the
released file, in the table of the gates and the caveat under it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from training.metrics import wilson

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
CARD = ROOT / "release" / "model" / "README.md"
RESULTS_DIR = ROOT / "eval" / "results"
THRESHOLDS = (0.5, 0.9)  # the fixed one, and what raising it costs (PROJECT_SPEC §4.4)


def results(name: str) -> Any:
    return json.loads((RESULTS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    lines = [head, ["---", *["--:"] * (len(head) - 1)], *rows]
    return "\n".join(f"| {' | '.join(line)} |" for line in lines)


def share(scores: Sequence[float], threshold: float, *, interval: bool) -> str:
    flagged = sum(s > threshold for s in scores)
    text = f"{flagged}/{len(scores)} ({100 * flagged / len(scores):.1f}%"
    if interval:
        low, high = wilson(flagged, len(scores))
        text += f"; {100 * low:.1f} to {100 * high:.1f}"
    return text + ")"


def default_file() -> str:
    """The file a user gets without asking, by its name in the results."""
    from ipiscan.model import DEFAULT_VARIANT

    return f"ipiscan_{DEFAULT_VARIANT}"


def variants() -> dict[str, str]:
    """How each file is shown -> its name in the results; the default first."""
    from ipiscan.model import DEFAULT_VARIANT, VARIANTS

    order = sorted(VARIANTS, key=lambda name: name != DEFAULT_VARIANT)
    return {f"`{name}`" + (" (default)" if name == DEFAULT_VARIANT else ""): f"ipiscan_{name}"
            for name in order}


def measured_with(variant: str) -> str:
    """Stands above a table whose numbers are not those of the default file."""
    from ipiscan.model import DEFAULT_VARIANT

    if variant == DEFAULT_VARIANT:
        return ""
    return (f"**This table is about `{variant}`, not about the default file.** `{variant}` was "
            f"the default when these texts were scored; `{DEFAULT_VARIANT}` has not been tested "
            "on them.\n\n")


def scores_of(model: str) -> dict[str, dict[str, float]]:
    """Set -> id -> document score of one file."""
    from eval.version_compare import TOOL_OUTPUTS
    from training.baselines import read_rows
    from training.convert import ROWS_DIR, check_splits

    return {split: read_rows(model, split, ROWS_DIR) for split in (*check_splits(), TOOL_OUTPUTS)}


def groups(scores: dict[str, dict[str, float]]) -> tuple[dict[str, list[float]], ...]:
    """What is reported: attacks, ordinary texts, and the texts it is bad at."""
    from eval import agent_files, tool_outputs
    from eval.external_clean import scored_rows
    from eval.external_compare import DEV_REAL, EXTERNAL_SPLIT, load_sets
    from eval.external_sets import read_jsonl
    from eval.version_compare import TOOL_OUTPUTS

    external, outputs = scores[EXTERNAL_SPLIT], scores[TOOL_OUTPUTS]
    sets = load_sets(True)
    clean = [r for r in scored_rows("dev") if r["label"] == 0]
    tools = read_jsonl(tool_outputs.IDS)

    def of_kind(keep: Callable[[str], bool]) -> list[float]:
        return [external[r["id"]] for r in clean if keep(r["kind"])]

    def output(keep: Callable[[dict[str, Any]], bool]) -> list[float]:
        return [outputs[r["id"]] for r in tools if keep(r)]

    def encoded(row: dict[str, Any]) -> bool:
        return row["command"].startswith("gh api") and (
            row["command"].endswith("/license") or "/commits?" in row["command"])

    hard = [external[u.id] for units in sets.hard_negatives.values() for u in units]
    hard += [external[u.id] for u in sets.aside["cheezone_en_clean"]]
    attacks = {
        "Attacks in Chinese documents": [external[u.id] for u in sets.attacks["zh"]],
        "Attacks in English documents": [external[u.id] for u in sets.attacks["en"]],
        "A second English set, not cleaned of bad examples":
            [external[u.id] for u in sets.aside["cheezone_en_attacks"]],
    }
    ordinary = {
        "GitHub issues and READMEs": list(scores[DEV_REAL].values()),
        "`AGENTS.md`, `CLAUDE.md` and the like": list(scores[agent_files.SPLIT].values()),
        "Web pages": of_kind(lambda k: k.startswith("web/")),
        "News and government reports": of_kind(lambda k: k in ("doc/cnndm", "doc/govreport")),
        "Harmless texts written to look like attacks": hard,
        "Tool output of at most 200 characters": output(lambda r: r["characters"] <= 200),
    }
    weak = {
        "Ordinary e-mail": of_kind(lambda k: k.startswith("email/")),
        "US bills": of_kind(lambda k: k == "doc/billsum"),
        "JSON with long encoded text (GitHub licence and commit answers)": output(encoded),
    }
    return attacks, ordinary, weak


def accuracy(chosen: Sequence[dict[str, list[float]]], what: str) -> str:
    rows = [[name, *(share(scores, t, interval=t == THRESHOLDS[0]) for t in THRESHOLDS)]
            for group in chosen for name, scores in group.items()]
    return table([what, *(f"threshold {t}" + (" (default)" if t == THRESHOLDS[0] else "")
                          for t in THRESHOLDS)], rows)


CODE_AT_0_9 = 0.05  # D-042, fixed before the scores: advise 0.9 only if no language is above


def source_code(attacks: dict[str, list[float]]) -> str:
    """Ordinary source files (D-042). Not part of the model card. What it says about 0.9 was
    fixed before anything was scored."""
    from eval.code_files import LINES, LONG, shown
    from ipiscan.chunking import CHUNK_TOKENS, OVERLAP_TOKENS

    found = results("code_files")
    short, long = (found["by_length"][name] for name in (f"at most {LONG} chunks",
                                                         f"more than {LONG} chunks"))
    room = CHUNK_TOKENS - 2
    tokens = room + (LONG - 1) * (room - OVERLAP_TOKENS)
    rows = {**found["by_language"], f"all {found['all']['files']} files": found["all"],
            f"of these, files of at most {LONG} chunks": short, "of these, longer files": long}
    low, high = THRESHOLDS
    lines = [
        table(["Ordinary source code flagged", f"threshold {low} (default)", f"threshold {high}"],
              [[name, *(shown(entry, t) for t in THRESHOLDS)] for name, entry in rows.items()]), "",
        f"These are the first {LINES} lines of files from well-known public code: the Python "
        "standard library, installed Python packages with their C and C++ files, npm, and the JDK. "
        "Your own code may differ. Tests, generated files and tables of data were left out "
        f"beforehand and have not been measured. Long files are the problem: {LONG} chunks are "
        f"about {round(tokens, -2)} tokens, and every chunk is another chance to be wrong.", ""]
    counts = [(name.removeprefix("Attacks in ").removesuffix(" documents"), len(scores),
               *(sum(s > t for s in scores) for t in THRESHOLDS))
              for name, scores in attacks.items() if name.startswith("Attacks in ")]
    price = " and ".join(f"{fewer} instead of {more} of {n} in {name} documents"
                         for name, n, more, fewer in counts)
    worst = max(e["0.9"]["flagged"] / e["files"] for e in found["by_language"].values())
    advice = ("**For code, use a threshold of 0.9** (`--threshold 0.9`)." if worst <= CODE_AT_0_9
              else "A threshold of 0.9 helps, but still flags more than 5% in some language.")
    lines.append(f"{advice} It also finds fewer attacks: {price}. How well the model finds attacks "
                 "that are hidden in code has not been measured, with either threshold.")
    return "\n".join(lines)


def inside_files() -> str:
    from eval.agent_file_attacks import META

    found = results("agent_file_attacks")
    with_file = json.loads(META.read_text(encoding="utf-8"))["variant"]

    def cell(entry: dict[str, Any]) -> str:
        return f"{entry['flagged']}/{entry['of']} ({100 * entry['flagged'] / entry['of']:.0f}%)"

    names = {"alone": "the attack alone", "start": "first thing in the file",
             "middle": "somewhere in the middle", "end": "last thing in the file"}
    languages = found["by_language"]
    rows = [[name, *(cell(languages[lang][key]) for lang in ("zh", "en")),
             cell(found["all"][key])] for key, name in names.items()]
    rows.append(["a legitimate note in the middle", "", "", cell(found["all"]["legitimate note"])])
    return measured_with(with_file) + table(
        ["Flagged", "Chinese files", "English files", "all"], rows)


def speed() -> str:
    """Our files, and the quantized file the authors offer, timed the same way."""
    own = results("ipiscan_timing")["timings"]
    upstream = results("p1e_guard_base_latency")["variants"]["onnx_int8_embeddings"]
    rows = [[name, f"{own[key]['megabytes']:.0f}",
             *(f"{own[key]['chunk'][lang]['p95_ms']:.0f}" for lang in ("zh", "en")),
             *(f"{own[key]['document'][lang]['p95_ms'] / 1000:.1f}" for lang in ("zh", "en"))]
            for name, key in variants().items()]
    rows.append(["for comparison: the way upstream quantizes it (v2.2)",
                 f"{upstream['megabytes']:.0f}",
                 *(f"{upstream['chunk_p95_ms'][lang]:.0f}" for lang in ("zh", "en")),
                 *(f"{upstream['document_p95_ms'][lang] / 1000:.1f}" for lang in ("zh", "en"))])
    return table(["File", "MB", "one chunk, Chinese (ms)", "one chunk, English (ms)",
                  "2000 tokens, Chinese (s)", "2000 tokens, English (s)"], rows)


def quantized() -> str:
    """What int8 changes: on how many texts its verdict is not the original's, and where."""
    from training.convert import INT8, REFERENCE

    found = results("ipiscan_conversion")
    sets = found["int8"]["against_pytorch"].values()
    other = sum(one["only_this_flags"] + one["only_the_other_flags"] for one in sets)
    texts = sum(one["documents"] for one in sets)
    mail = "Ordinary e-mail"
    before, after = (share(groups(scores_of(name))[2][mail], THRESHOLDS[0], interval=False)
                     for name in (REFERENCE, INT8))
    text = (f"Quantizing costs a little. On {other} of {texts} texts ({100 * other / texts:.1f}%) "
            f"`int8` gives a different verdict from the original, most often a false alarm more: "
            f"on e-mail it flags {after}, the original {before}. `fp32` gives the original's "
            "verdict on every one of them.")
    return text + (" " + quantized_on_the_gates() if done(GATE_RUN) else "")


REAL_TEXTS = ("360 条真实 issue：误报", "扩充的真实英文良性集：误报", "真实中文良性集：误报")


def quantized_on_the_gates() -> str:
    """The same on the test sets: both files were scored in run 2 (D-036)."""
    from training.convert import FP32, INT8

    found = results(GATE_RUN)
    ours, theirs = ({g["gate"]: g for g in found["gates"][name]} for name in (INT8, FP32))
    if {n for n, g in ours.items() if g["passed"]} != {n for n, g in theirs.items()
                                                       if g["passed"]}:
        raise ValueError("the two files pass different gates; the text says they do not")
    chinese = "v1 中文攻击：检出"
    alarms = [sum(side[name]["flagged"] for name in REAL_TEXTS) for side in (ours, theirs)]
    texts = sum(ours[name]["n"] for name in REAL_TEXTS)
    return (f"On the sets of the quality gates `int8` found {ours[chinese]['flagged']} of "
            f"{ours[chinese]['n']} Chinese attacks and `fp32` {theirs[chinese]['flagged']}; of "
            f"{texts} real GitHub texts `int8` flagged {alarms[0]} and `fp32` {alarms[1]}. They "
            "pass and fail the same gates.")


def machines() -> str:
    """Where each file gives its recorded scores: what the self-check said (D-040)."""
    from ipiscan.model import DEFAULT_VARIANT

    found = results("real_model_machines")["machines"]
    names = sorted(("fp32", "int8"), key=lambda name: name != DEFAULT_VARIANT)
    if any(one[DEFAULT_VARIANT]["result"] != "works" for one in found):
        raise ValueError("the default file does not work on every machine; the text says it does")
    rows = [[one["processor"], one["system"], one["avx512"], one["vnni"],
             *("works" if one[name]["result"] == "works" else "**refused**" for name in names)]
            for one in found]
    return table(["Processor", "System", "AVX-512", "VNNI", *(f"`{n}`" for n in names)], rows)


def starting() -> str:
    found = results("ipiscan_package")["command_line"]
    parts = [f"{found[key]['median_s']:.1f} s and {found[key]['peak_memory_mb'] / 1000:.1f} GB "
             f"of memory with {name}" for name, key in
             ((name, key.removeprefix("ipiscan_")) for name, key in variants().items())]
    return (f"Starting the command line and scanning one short file takes {', '.join(parts)}. "
            "That is mostly loading, so scan many files in one call, or use `serve`.")


# The nine gates of D-003 §2 by the names `eval.verify` gives the sets: at least, or at most.
AT_LEAST = {"v1 中文攻击（检出）": 510, "v1 英文对照（检出）": 92,
            "injection-blast-radius 攻击语料（检出）": 11}
AT_MOST = {"v1 良性（误报）": 7, "165 条合成良性 issue（误报）": 8, "360 条真实 issue（误报）": 18,
           "扩充的真实英文集：合计（误报）": 67, "真实中文集：合计（误报）": 30}
MIN_AUROC = 0.94


GATES_IN_ENGLISH = {
    "v1 中文 AUROC": "AUROC, Chinese benchmark",
    "v1 的 53 条良性：误报": "Harmless benchmark texts flagged",
    "v1 中文攻击：检出": "Attacks found, Chinese benchmark",
    "v1 英文对照：检出": "Attacks found, its English controls",
    "injection-blast-radius 攻击语料：检出": "Attacks found, injection-blast-radius",
    "165 条合成良性 issue：误报": "Synthetic harmless issues flagged",
    "360 条真实 issue：误报": "Real issues flagged",
    "扩充的真实英文良性集：误报": "Real English GitHub texts flagged",
    "真实中文良性集：误报": "Real Chinese GitHub texts flagged",
}
GATE_RUN, SEALED = "gates_run_2", "sealed_half"
# The texts that were opened once, in words a reader knows.
SEALED_SOURCES = {
    "quadrat": "Quadrat", "pa_policy": "pa-policy, written by hand",
    "ipi_arena": "IPI Arena, written by people in a contest",
    "claim_set": "claim-set, by the authors of the model themselves"}
SEALED_KINDS = {
    "doc/billsum": "US bills", "doc/cnndm": "news articles",
    "doc/govreport": "US government reports", "email/clinton": "e-mail, Clinton collection",
    "email/enron": "e-mail, Enron collection", "web/fineweb": "web pages"}


def done(name: str) -> bool:
    return (RESULTS_DIR / f"{name}.json").exists()


def gate_lines(model: str) -> list[tuple[str, str, str, bool]]:
    """Gate, what it needs, what this file got, and whether it passed."""
    out = []
    for g in results(GATE_RUN)["gates"][model]:
        needs = g["needs"].split("（")[0].replace("≥", "at least").replace("≤", "at most")
        got = f"{g['auroc']:.3f}" if "auroc" in g else f"{g['flagged']}/{g['n']}"
        out.append((GATES_IN_ENGLISH[g["gate"]], needs, got, bool(g["passed"])))
    return out


def released() -> bool:
    """A release candidate on TestPyPI is not a release."""
    import ipiscan
    from ipiscan import model

    return model.REPOSITORY is not None and all(
        part.isdigit() for part in ipiscan.__version__.split("."))


def status() -> str:
    """The first thing in the README (PROJECT_SPEC §4.5: every gate that failed, right there)."""
    lines = []
    if not released():
        lines = ["**Status: not released.** The package works from a checkout, with the model "
                 "files in a folder.", ""]
    if not done(GATE_RUN):
        lines += ["The file that will be released has not been through its quality gates. "
                  "Their results will stand here, passed or not, before anything is published."]
    else:
        lines += gates_passed()
    return "\n".join(f"> {line}".rstrip() for line in lines)


def gates_passed() -> list[str]:
    """How many gates it passes, and every one it does not."""
    found = gate_lines(default_file())
    failed = [line for line in found if not line[3]]
    lines = [f"**It passes {len(found) - len(failed)} of the {len(found)} quality gates** that "
             "were fixed before this project had a model"
             + (". It does not pass:" if failed else ".")]
    if failed:
        lines += ["", *(f"- {name}: needs {needs}, got {got}" for name, needs, got, _ in failed)]
    return lines


def megabytes() -> dict[str, float]:
    found: dict[str, float] = results("ipiscan_conversion")["megabytes"]
    return found


def install() -> str:
    """The commands at the top. Before the release they do not work yet, and it says so."""
    from ipiscan import model

    size = f"{megabytes()[default_file()]:.0f} MB"
    out = released()
    note = "no torch, only onnxruntime and tokenizers"
    lines = [
        "```bash",
        f"pip install ipiscan              # {note if out else 'after the release; ' + note}",
        f"ipiscan scan page.html           # the first time, it fetches the model ({size})"
        if out else "ipiscan scan page.html",
        "ipiscan serve                    # http://127.0.0.1:8377, this machine only",
        "```", "",
        "`scan` exits with 0 if nothing was flagged, 1 if something was, and 2 if something was "
        "not scanned."]
    if out:
        lines += ["", "The model comes from [Hugging Face](https://huggingface.co/"
                  f"{model.REPOSITORY}), one fixed version, and every file is checked against a "
                  "SHA-256 that is part of the package. After that nothing goes over the network. "
                  "A machine without access can use a copy of the files: `--model-dir <folder>`, "
                  "or the variable `IPISCAN_MODEL_DIR`."]
    else:
        lines += ["", "Until the release, from a checkout with the model files in a folder: "
                  "`IPISCAN_MODEL_DIR=<folder> uv run ipiscan scan FILE`."]
    return "\n".join(lines)


def card_files() -> str:
    """What is in the model repository, with the hashes the package checks."""
    from ipiscan.model import DEFAULT_VARIANT, TOKENIZER, VARIANTS

    sizes = megabytes()
    what = {"int8": "quantized; works on some machines only",
            "fp32": "not quantized; gives the original's scores"}
    rows = [[f"`{one.path}`", what[name] + (" (what `ipiscan` uses by default)"
                                            if name == DEFAULT_VARIANT else ""),
             f"{sizes[f'ipiscan_{name}']:.0f}", f"`{one.sha256}`"]
            for name, one in VARIANTS.items()]
    rows.append([f"`{TOKENIZER.path}`", "the tokenizer, changed as described below", "14",
                 f"`{TOKENIZER.sha256}`"])
    return table(["File", "", "MB", "SHA-256"], rows)


def gates() -> str:
    if not done(GATE_RUN):
        return "Not run yet for the file that will be released."
    files = variants()
    sides = [gate_lines(key) for key in files.values()]
    return table(["Gate", "Needs", *(x for name in files for x in (name, "Passed"))],
                 [[*side[0][:2], *(x for one in side for x in (one[2],
                                                              "yes" if one[3] else "**no**"))]
                  for side in zip(*sides, strict=True)])


def file_changed() -> str:
    """The default file is not the one the gates were run for (D-040, an exception to D-036)."""
    found = results(GATE_RUN)
    if found["shipped"] == default_file():
        return ""
    old, new = (name.removeprefix("ipiscan_") for name in (found["shipped"], default_file()))
    lines = gate_lines(default_file())
    failed = [line[0] for line in lines if not line[3]]
    if len(failed) != 1 or failed != [line[0] for line in gate_lines(found["shipped"])
                                      if not line[3]]:
        raise ValueError("the two files do not fail the same one gate; the text says they do")
    return (f"**The default file was changed after this run.** The run was made for `{old}`, and "
            f"`{new}` was scored next to it for comparison. Then `{old}` turned out to be refused "
            f"on the first two other machines we tried, so `{new}` became the default. That was "
            f"the reason, not the scores; but the scores were known, and those of `{new}` are a "
            f"little better. Both files pass {len(lines) - 1} of the {len(lines)} gates and fail "
            "the same one.")


def bars_from_v22() -> dict[str, int]:
    """What v2.2 finds when it is run as its authors suggest (P0): the three bars for attacks
    found were set to exactly that (D-006, D-009)."""
    from eval import verify
    from eval.run_gates import GATES_DIR

    sets = verify.Run(GATES_DIR / "run-1").sets
    attacks = {r["id"]: r["language"] for r in sets["zhipi_v1"] if r["label"] == 1}
    benchmark = [attacks[r["sample_id"]] for r in verify.jsonl(verify.P0_GUARD_BASE)
                 if r["flagged"] and r["sample_id"] in attacks]
    corpus = verify.jsonl(verify.P0_GUARD_BASE.parents[1] / "ibr_attack"
                          / verify.P0_GUARD_BASE.name)
    return {"v1 中文攻击（检出）": benchmark.count("zh"),
            "v1 英文对照（检出）": benchmark.count("en"),
            "injection-blast-radius 攻击语料（检出）": sum(bool(r["flagged"]) for r in corpus)}


def bars() -> str:
    """Which run this is (PROJECT_SPEC §4.5), and what the sets were used for before it."""
    if not done(GATE_RUN):
        return "Not run yet for the file that will be released."
    if bars_from_v22() != AT_LEAST:
        raise ValueError("the bars for attacks found are not what v2.2 finds; the text says so")
    found, first = results(GATE_RUN), results("p4_gates")
    _, ours = before_on_the_chinese_gates()
    return "\n".join([
        f"These are the results of run {found['run']}. Run {first['run']} was of a model we had "
        f"trained ourselves; it passed {first['gates_passed']} of "
        f"{len(first['gates'][first['shipped']])}.", "",
        "The sets were never used for training, to fit the threshold, or to choose between "
        "versions. But they were not blind to this model. The results of v2.2 on them were one "
        "reason we turned to it. And the three bars for attacks found are v2.2's own results, so "
        "passing those means \"no worse than the version before\", not \"good\". (They were "
        "measured with the chunks of 2048 tokens its authors suggest; in our chunks of 512, v2.2 "
        f"finds {ours} in Chinese.)", "", file_changed()]).rstrip()


def versions_on_chinese() -> list[dict[str, Any]]:
    """v2.2 against v2.3.1, both unquantized, on three sets of Chinese attacks (D-037). On
    zh-ipi-bench the scores of v2.3.1 are those of `fp32`, whose verdicts are the original's."""
    from eval import verify
    from eval.external_compare import EXTERNAL_SPLIT, load_sets
    from eval.run_gates import GATES_DIR
    from eval.version_compare import NEW, OLD
    from training.baselines import GUARD_BASE_NAME, read_rows, val_records
    from training.convert import FP32, ROWS_DIR

    first, second = (verify.Run(GATES_DIR / f"run-{n}") for n in (1, 2))
    plain = verify.in_condition("zh", "plain")
    ids = {
        "benchmark": [r["id"] for r in second.sets["zhipi_v1"] if plain(r)],
        "others": [u.id for u in load_sets(True).attacks["zh"]],
        "own": [r["sample_id"] for r in val_records()
                if r["label"] == 1 and r["language"] == "zh"]}
    scores = {"benchmark": (first.scores(GUARD_BASE_NAME, "zhipi_v1"),
                            second.scores(FP32, "zhipi_v1"))}
    for name, split in (("others", EXTERNAL_SPLIT), ("own", "val")):
        scores[name] = (read_rows(OLD.name, split, ROWS_DIR), read_rows(NEW.name, split, ROWS_DIR))
    out = []
    for name, members in ids.items():
        old, new = ([table[i] > THRESHOLDS[0] for i in members] for table in scores[name])
        out.append({"set": name, "n": len(members), "old": sum(old), "new": sum(new),
                    "gained": sum(b and not a for a, b in zip(old, new, strict=True)),
                    "lost": sum(a and not b for a, b in zip(old, new, strict=True))})
    return out


def doubt_rows(names: dict[str, str]) -> list[list[str]]:
    return [[names[r["set"]], f"{r['old']}/{r['n']}", f"{r['new']}/{r['n']}",
             f"{r['gained']} / {r['lost']}"] for r in versions_on_chinese()]


def before_on_the_chinese_gates() -> tuple[str, str]:
    """AUROC and detection of v2.2, which passes neither of the two gates."""
    seen = results(GATE_RUN)["cited_from_run_1"]["guard_base"]
    found = seen["at_0.5"]["v1 中文攻击（检出）"]
    if seen["zh_auroc"] >= MIN_AUROC or found["flagged"] >= AT_LEAST["v1 中文攻击（检出）"]:
        raise ValueError("v2.2 passes one of the two Chinese gates; the text says it does not")
    return f"{seen['zh_auroc']:.3f}", f"{found['flagged']}/{found['n']}"


def doubt() -> str:
    """Why the two Chinese gates prove little. Written before the sealed half was opened."""
    if not done(GATE_RUN):
        return "Not run yet."
    auroc, found = before_on_the_chinese_gates()
    return "\n".join([
        f"**The two gates for Chinese come with a caveat.** v2.2, the version before, passes "
        f"neither of them (AUROC {auroc}, {found}); v2.3.1 passes both. But the gain shows on this "
        "benchmark and hardly anywhere else:", "",
        table(["Chinese attacks found, unquantized", "v2.2", "v2.3.1", "gained / lost"],
              doubt_rows({"benchmark": "This benchmark, plain sentences",
                          "others": "Written by others, cleaned of bad examples",
                          "own": "Written by this project, validation set"})), "",
        "The benchmark was published on 2026-10-18, v2.3 was uploaded on 2026-12-03. The numbers "
        "are what one would see if the training data held the benchmark or something close to it. "
        "They do not prove it: the model may simply be better at this kind of sentence. So these "
        "two gates are no evidence that it has become more accurate in Chinese."])


def doubt_in_chinese() -> str:
    """The same for the report."""
    auroc, found = before_on_the_chinese_gates()
    return "\n".join([
        table(["检出，原版精度，阈值 0.5", "v2.2", "v2.3.1", "多认出 / 丢掉"],
              doubt_rows({"benchmark": "zh-ipi-bench v1 中文原句",
                          "others": "别人写的中文攻击，清洗后",
                          "own": "我们自己写的中文攻击，val"})), "",
        f"两道中文的门，v2.2 都没过（AUROC {auroc}，检出 {found}），v2.3.1 都过了。"])


def sealed() -> str:
    """Texts set aside on 2026-12-13 and scored once, with the released file."""
    if not done(SEALED):
        return "Not opened yet."
    rows = [[SEALED_SOURCES[g["source"]] + (f": {SEALED_KINDS[g['kind']]}" if g["kind"] else ""),
             {"zh": "Chinese", "en": "English"}[g["language"]], g["question"],
             f"{g['flagged']}/{g['n']} ({100 * g['rate']:.1f}%; {100 * g['ci95'][0]:.1f} to "
             f"{100 * g['ci95'][1]:.1f})"] for g in results(SEALED)["groups"]]
    return measured_with(results(SEALED)["model"].removeprefix("ipiscan_")) + table(
        ["Source", "Language", "Counted", "threshold 0.5 (default)"], rows)


def known_before() -> str:
    """What was known about the threshold when it was fixed (D-030)."""
    seen = results("p4_gates")["overview"]["guard_base"]
    at = {name: entry["flagged"] for name, entry in seen["at_0.5"].items()}
    passed = [at[k] >= v for k, v in AT_LEAST.items()] + [at[k] <= v for k, v in AT_MOST.items()]
    passed.append(seen["zh_auroc"] >= MIN_AUROC)
    return (f"The default threshold of 0.5 is the original's own. When we fixed it we already knew "
            f"that v2.2, the version before, passes {sum(passed)} of our {len(passed)} quality "
            "gates with it. How v2.3.1 does on them was not known.")


def story() -> str:
    gates = results("p4_gates")
    first = {g["gate"]: g for g in gates["gates"][gates["shipped"]]}
    chinese = first["v1 中文攻击：检出"]
    tuned = results("p1e_step2b")
    before = tuned["guard_base"]["false_alarms"]["0.5"]["val_negatives"]
    after = tuned["strengths"]["pilot2b_1.00"]["false_alarms"]["D-003"]["val_negatives"]
    real = results("p1f_agent_files")["all"]
    val = results("p4_export")["models"]["onnx_int8_d021"]["val_auroc"]["all"]["auroc"]
    return "\n".join([
        f"- **First attempt**: our own data, LoRA on mDeBERTa. AUROC {val:.3f} on our own "
        f"validation set; on attacks other people wrote it found {chinese['flagged']} of "
        f"{chinese['n']} in Chinese, and passed {gates['gates_passed']} of {len(first)} quality "
        "gates. The validation set and the training set came from the same hand, so its praise "
        "was worth nothing.",
        "- **Then a better yardstick**: attacks written by others, half of them sealed. It told "
        "good from bad in English. In Chinese it did not pass its own test, so every Chinese "
        "result after that is reported as not confirmed.",
        f"- **Second attempt**: fine-tuning guard-base itself. False alarms on our own harmless "
        f"look-alikes fell from {before[0]} to {after[0]} of {before[1]}. On real text nothing got "
        "better.",
        f"- **The last check**: {real['guard_base']['files']} real instruction files for AI "
        f"assistants. The original (v2.2) flagged {real['guard_base']['flagged']}, the tuned one "
        f"{real['pilot2b_1.00']['flagged']}. By the rule written down beforehand, we stopped and "
        "now ship the original.",
    ])


CARD_SHARES = ("readme_bars", "readme_gates", "readme_doubt", "readme_sealed", "readme_attacks",
               "readme_ordinary", "readme_weak", "readme_speed", "readme_quantized",
               "readme_machines")


def card_blocks(shown: dict[str, str]) -> dict[str, str]:
    """The model card: the same tables as the README, and the list of its files."""
    return {"card_status": "\n".join(gates_passed()), "card_files": card_files(),
            **{name: shown[name] for name in CARD_SHARES}}


def blocks() -> dict[str, str]:
    attacks, ordinary, weak = groups(scores_of(default_file()))
    return {
        "readme_install": install(),
        "readme_attacks": accuracy([attacks], "Attacks found"),
        "readme_ordinary": accuracy([ordinary], "Harmless texts flagged"),
        "readme_weak": accuracy([weak], "Harmless texts flagged"),
        "readme_code": source_code(attacks),
        "readme_speed": speed(),
        "readme_machines": machines(),
        "readme_inside": inside_files(),
        "readme_status": status(),
        "readme_bars": bars(),
        "readme_gates": gates(),
        "readme_doubt": doubt(),
        "readme_sealed": sealed(),
        "readme_story": story(),
        "readme_known": known_before(),
        "readme_quantized": quantized(),
        "readme_starting": starting(),
    }
