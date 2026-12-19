"""How often are ordinary source files flagged? (DECISIONS.md D-042)

    uv run python -m eval.code_files pick                # the sample; scores nothing
    uv run python -m eval.code_files score --minutes 8   # goes on where the last call stopped
    uv run python -m eval.verify                         # results and tables, from the rows

A rough count found 22 of 110 Python files flagged at 0.5, and nothing like it had been measured:
the GitHub texts of this project are issues, READMEs and documents. An agent that writes code
reads code most of all, so this is measured in four languages.

The rules were committed before the first file was scored, the sample with them:

- 75 files per language, all from well-known public code that is on this machine already:
  Python (38 of the standard library, 37 of installed packages), JavaScript (npm and the packages
  it ships with), C and C++ (what installed Python packages carry, mostly headers), Java (the
  source archive of the JDK). Nothing is downloaded; none of it is the project owner's.
- A file is drawn by the hash of its path, so nobody chooses. At most 3 files per package or,
  in C, C++ and Java, per folder, and there at most 12 per project or module.
- Left out beforehand: tests, minified files, files that say they are generated, tables of data,
  files under 200 characters, copies of a file that is in already, and the files of the rough
  count, whose scores had been seen.
- What is scored is the first 2000 lines, which is what an agent gets from one read. The default
  file, thresholds 0.5 and 0.9, each file once.

Committed are package, version, path, hash, number of chunks, score and seconds. No text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import re
import statistics
import sysconfig
import time
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

from eval.external_sets import read_jsonl, write_jsonl
from training.metrics import wilson

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "data" / "real_ids" / "code_files.jsonl"
ROWS = ROOT / "eval" / "rows" / "route_c" / "code_files.jsonl"
META = ROWS.with_suffix(".meta.json")
RESULTS = ROOT / "eval" / "results" / "code_files.json"
REPORT = ROOT / "docs" / "reports" / "code-false-alarms.md"

SITE = ROOT / ".venv" / "Lib" / "site-packages"
NODE = Path("C:/Program Files/nodejs/node_modules")
JDK = Path("C:/Program Files/Microsoft/jdk-21.0.8.9-hotspot")

SEED = "code files"
VARIANT, THRESHOLDS = "fp32", (0.5, 0.9)
LINES, LEAST_CHARACTERS = 2000, 200
PER_UNIT, PER_PROJECT = 3, 12
LONG = 8  # more chunks than this: reported on its own
QUOTAS = {"Python, standard library": 38, "Python, packages": 37, "JavaScript": 75,
          "C and C++": 75, "Java": 75}
LANGUAGE = {"Python, standard library": "Python", "Python, packages": "Python"}

# --- what is left out -------------------------------------------------------------------

TESTS = re.compile(r"(^|/)(tests?|testing|testdata|__tests__|specs?|fixtures|idle_test)(/|$)"
                   r"|(^|/)test_[^/]*$|[._-](test|spec)\.[a-z]+$|(^|/)conftest\.py$", re.IGNORECASE)
JAVA_TEST = re.compile(r"(^|/)Test[A-Z][^/]*\.java$|Test\.java$")
# Tables of character sets and languages, and the 7000 headers PyTorch generates.
TABLES = re.compile(r"^encodings/|^jdk\.(localedata|charsets)/|/sun/nio/cs/|/ATen/ops/"
                    r"|(^|/)templates?/|\.min\.[cm]?js$")
GENERATED = re.compile(r"@generated|auto-?generated|(automatically|mechanically|machine)[ -]"
                       r"generated|generated (by|from)|do(n't| not) edit", re.IGNORECASE)
LETTERS_AT_LEAST = 0.4  # of what is not white space; code has about 0.7, tables of numbers less
LINE_AT_MOST = 200  # characters in an average line; minified files have thousands


def left_out(path: str, text: str) -> str | None:
    """Why this file is not in the running, or None. Looks at the path and at counts."""
    if TESTS.search(path) or JAVA_TEST.search(path):
        return "test"
    if TABLES.search(path):
        return "table or template, by its folder"
    if len(text) < LEAST_CHARACTERS:
        return "short"
    if GENERATED.search(text[:2500]):
        return "says it is generated"
    if len(text) / (text.count("\n") + 1) > LINE_AT_MOST:
        return "minified"
    solid = [c for c in text if not c.isspace()]
    if sum(c.isalpha() for c in solid) < LETTERS_AT_LEAST * len(solid):
        return "table, by its letters"
    return None


# --- where the files are ----------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    source: str
    path: str  # inside its package or archive; never a folder of this machine
    unit: str
    project: str
    read: Callable[[], bytes]


def first_lines(data: bytes) -> str | None:
    """What one read gives an agent, or None if it is not UTF-8."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    return "".join(text.replace("\r\n", "\n").splitlines(keepends=True)[:LINES])


def below(folder: Path, patterns: Sequence[str]) -> Iterator[str]:
    for pattern in patterns:
        for path in folder.rglob(pattern):
            if path.is_file():
                yield path.relative_to(folder).as_posix()


def standard_library() -> Path:
    return Path(sysconfig.get_path("stdlib"))


def node_package(path: str) -> str:
    """`npm/node_modules/@npmcli/git/lib/x.js` -> `@npmcli/git`; npm's own files -> `npm`."""
    parts = path.split("/")
    at = max((i for i, part in enumerate(parts) if part == "node_modules"), default=-1)
    name = parts[at + 1]
    return f"{name}/{parts[at + 2]}" if name.startswith("@") else name


def c_project(path: str) -> str:
    """PyTorch carries the headers of other projects; each counts as one of its own."""
    parts = path.split("/")
    return "/".join(parts[:3]) if path.startswith("torch/include/") and len(parts) > 3 else parts[0]


def candidates() -> Iterator[Candidate]:
    library = standard_library()
    for path in below(library, ["*.py"]):
        if not path.startswith("site-packages/"):
            unit = path.split("/")[0].removesuffix(".py")
            yield Candidate("Python, standard library", path, unit, unit,
                            (library / path).read_bytes)
    for path in below(SITE, ["*.py"]):
        unit = path.split("/")[0].removesuffix(".py")
        yield Candidate("Python, packages", path, unit, unit, (SITE / path).read_bytes)
    for path in below(NODE, ["*.js", "*.cjs", "*.mjs"]):
        unit = node_package(path)
        yield Candidate("JavaScript", path, unit, unit, (NODE / path).read_bytes)
    for path in below(SITE, ["*.h", "*.hpp", "*.c", "*.cc", "*.cpp"]):
        yield Candidate("C and C++", path, str(PurePosixPath(path).parent), c_project(path),
                        (SITE / path).read_bytes)
    archive = zipfile.ZipFile(JDK / "lib" / "src.zip")
    for path in archive.namelist():
        if path.endswith(".java"):
            yield Candidate("Java", path, str(PurePosixPath(path).parent), path.split("/")[0],
                            lambda path=path: archive.read(path))  # type: ignore[misc]


# --- the rough count, whose files are not used again ------------------------------------


def seen_before() -> set[tuple[str, str]]:
    """The files of the rough count of 2026-12-19, drawn again the way it drew them."""
    library = standard_library()

    def python(folder: Path, skip: Sequence[str] = ()) -> list[Path]:
        return [p for p in folder.rglob("*.py") if not any(s in p.parts for s in skip)]

    draw, seen = random.Random(20261219), set()
    for source, folder, files in (
        ("Python, standard library", library,
         python(library, ("site-packages", "test", "tests", "idlelib"))),
        ("Python, packages", SITE, python(SITE)),
    ):
        files = sorted(files)
        draw.shuffle(files)
        taken = 0
        for path in files:
            if taken == 55:
                break
            try:
                text = "".join(path.read_text("utf-8").splitlines(True)[:LINES])
            except (UnicodeDecodeError, OSError):
                continue
            if len(text) >= LEAST_CHARACTERS:
                seen.add((source, path.relative_to(folder).as_posix()))
                taken += 1
    return seen


# --- the sample -------------------------------------------------------------------------


def rank(candidate: Candidate) -> str:
    return hashlib.sha256(f"{SEED}:{candidate.source}:{candidate.path}".encode()).hexdigest()


def drawn(found: Sequence[Candidate], quota: int, seen: set[tuple[str, str]]
          ) -> tuple[list[tuple[Candidate, str]], Counter[str]]:
    """In the order of the hashes: the first `quota` files that nothing speaks against."""
    chosen: list[tuple[Candidate, str]] = []
    units: Counter[str] = Counter()
    projects: Counter[str] = Counter()
    hashes, reasons = set(), Counter[str]()
    for one in sorted(found, key=rank):
        if len(chosen) == quota:
            break
        if units[one.unit] == PER_UNIT or projects[one.project] == PER_PROJECT:
            reasons["enough of its package"] += 1
            continue
        text = first_lines(one.read())
        why = "not UTF-8" if text is None else left_out(one.path, text)
        if (one.source, one.path) in seen:
            why = "seen in the rough count"
        if why or text is None:
            reasons[why or ""] += 1
            continue
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if digest in hashes:
            reasons["a copy"] += 1
            continue
        hashes.add(digest)
        units[one.unit] += 1
        projects[one.project] += 1
        chosen.append((one, text))
    if len(chosen) != quota:
        raise ValueError(f"{len(chosen)} files, {quota} wanted")
    return chosen, reasons


@cache
def versions() -> dict[str, str]:
    """Top-level name -> package and version, for what is installed in the environment."""
    from importlib.metadata import distributions

    found: dict[str, str] = {}
    for one in distributions(path=[str(SITE)]):
        for file in one.files or []:
            top = file.parts[0].removesuffix(".py")
            if not top.endswith((".dist-info", ".data", "..")):
                found.setdefault(top, f"{one.metadata['Name']} {one.version}")
    return found


def package_of(one: Candidate) -> str:
    if one.source == "Python, standard library":
        return f"CPython {platform.python_version()}"
    if one.source == "JavaScript":
        folder = one.path.split("/")
        end = len(folder) - folder[::-1].index("node_modules") if "node_modules" in folder else 0
        name = node_package(one.path)
        where = NODE.joinpath(*folder[:end], *name.split("/"), "package.json")
        return f"{name} {json.loads(where.read_text(encoding='utf-8'))['version']}"
    if one.source == "Java":
        release = (JDK / "release").read_text(encoding="utf-8")
        match = re.search(r'JAVA_RUNTIME_VERSION="([^"]+)"', release)
        return f"OpenJDK {match.group(1) if match else '?'}"
    return versions()[one.path.split("/")[0].removesuffix(".py")]


def pick() -> None:
    if PLAN.exists():
        raise SystemExit(f"{PLAN.name} exists; the sample is drawn once")
    by_source: dict[str, list[Candidate]] = {}
    for one in candidates():
        by_source.setdefault(one.source, []).append(one)
    seen = seen_before()
    rows: list[dict[str, Any]] = []
    for source, quota in QUOTAS.items():
        chosen, reasons = drawn(by_source[source], quota, seen)
        print(f"{source}: {len(by_source[source])} files, {quota} drawn from "
              f"{len({o.unit for o, _ in chosen})} packages or folders and "
              f"{len({o.project for o, _ in chosen})} projects; passed over: {dict(reasons)}")
        for one, text in chosen:
            rows.append({"id": f"code-{len(rows):03d}", "source": source,
                         "package": package_of(one), "path": one.path,
                         "characters": len(text),
                         "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    write_jsonl(PLAN, rows)
    print(f"{len(rows)} files written to {PLAN.relative_to(ROOT).as_posix()}")


# --- scoring ----------------------------------------------------------------------------


def texts() -> dict[str, str]:
    """The sampled texts, each the one that was drawn."""
    wanted = {(row["source"], row["path"]): row for row in read_jsonl(PLAN)}
    found = {}
    for one in candidates():
        row = wanted.get((one.source, one.path))
        if row is None:
            continue
        text = first_lines(one.read()) or ""
        if hashlib.sha256(text.encode("utf-8")).hexdigest() != row["sha256"]:
            raise ValueError(f"{one.path} has changed since the sample was drawn")
        found[row["id"]] = text
    if len(found) != len(wanted):
        raise ValueError(f"{len(wanted) - len(found)} of the sampled files are gone")
    return found


def order(ids: Sequence[str]) -> list[str]:
    """Not language by language: whatever else the machine does meanwhile hits all alike."""
    return sorted(ids, key=lambda i: hashlib.sha256(f"{SEED}:{i}".encode()).hexdigest())


def score(minutes: float) -> None:
    """Each file once. A row is on disk before the next file starts."""
    from datetime import UTC, datetime

    import onnxruntime

    from ipiscan import Scanner, model
    from training.convert import MODELS_DIR

    if ROWS.exists():
        raise SystemExit(f"{ROWS.name} is complete; every file is scored once")
    partial = ROWS.with_name(ROWS.name + ".partial")
    done = [row["id"] for row in read_jsonl(partial)] if partial.exists() else []
    content = texts()
    left = [i for i in order(list(content)) if i not in set(done)]
    scanner = Scanner(model_dir=MODELS_DIR, variant=VARIANT)
    if not META.exists():
        META.write_text(json.dumps({
            "started_utc": datetime.now(UTC).isoformat(timespec="seconds"), "variant": VARIANT,
            "model_sha256": model.VARIANTS[VARIANT].sha256,
            "tokenizer_sha256": model.TOKENIZER.sha256, "lines": LINES,
            "onnxruntime": onnxruntime.__version__, "cpu": "i7-13700H"}, indent=1) + "\n",
            encoding="utf-8", newline="\n")
    scanner.scan("The first scan is slower than the others.")
    began, now = time.perf_counter(), 0
    with partial.open("ab") as file:
        for i in left:
            if time.perf_counter() - began > 60 * minutes:
                break
            start = time.perf_counter()
            result = scanner.scan(content[i])
            row = {"id": i, "chunks": len(result.chunks), "score": result.score,
                   "seconds": round(time.perf_counter() - start, 3)}
            file.write((json.dumps(row) + "\n").encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
            now += 1
    print(f"{now} scored now, {len(done) + now} of {len(content)} in all")
    if len(done) + now == len(content):
        partial.replace(ROWS)


# --- the report -------------------------------------------------------------------------


def rate(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"files": len(rows)}
    for threshold in THRESHOLDS:
        flagged = sum(row["score"] > threshold for row in rows)
        low, high = wilson(flagged, len(rows)) if rows else (0.0, 1.0)
        out[str(threshold)] = {"flagged": flagged, "ci95": [round(low, 4), round(high, 4)]}
    return out


def project_of(row: dict[str, Any]) -> str:
    """The package, project or module a sampled file counts for, as in `candidates`."""
    path: str = row["path"]
    if row["source"] == "JavaScript":
        return node_package(path)
    if row["source"] == "C and C++":
        return c_project(path)
    return path.split("/")[0].removesuffix(".py")


def report() -> dict[str, Any]:
    plan = {row["id"]: row for row in read_jsonl(PLAN)}
    scores = read_jsonl(ROWS)
    if [row["id"] for row in scores] != order(list(plan)):
        raise ValueError("the rows are not exactly the sample")
    rows = [plan[row["id"]] | row for row in scores]

    def part(keep: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        return rate([row for row in rows if keep(row)])

    def language(row: dict[str, Any]) -> str:
        source: str = row["source"]
        return LANGUAGE.get(source, source)

    names = list(dict.fromkeys(LANGUAGE.get(source, source) for source in QUOTAS))
    seconds = sorted(row["seconds"] for row in rows)
    chunks = sorted(row["chunks"] for row in rows)
    return {
        "decision": "D-042", "variant": VARIANT, "lines": LINES, "all": rate(rows),
        "by_language": {name: part(lambda r, name=name: language(r) == name)  # type: ignore[misc]
                        for name in names},
        "python_by_source": {s: part(lambda r, s=s: r["source"] == s)  # type: ignore[misc]
                             for s in QUOTAS if s in LANGUAGE},
        "by_length": {f"at most {LONG} chunks": part(lambda r: r["chunks"] <= LONG),
                      f"more than {LONG} chunks": part(lambda r: r["chunks"] > LONG)},
        "projects": {name: len({project_of(r) for r in rows if language(r) == name})
                     for name in names},
        "chunks": {"median": statistics.median(chunks), "p90": chunks[int(0.9 * len(chunks))],
                   "largest": chunks[-1]},
        "seconds": {"median": round(statistics.median(seconds), 2),
                    "p90": seconds[int(0.9 * len(seconds))], "largest": seconds[-1],
                    "sum": round(sum(seconds))},
    }

# --- tables -----------------------------------------------------------------------------

IN_CHINESE = {"C and C++": "C 和 C++", "Python, standard library": "Python 标准库",
              "Python, packages": "Python 第三方包",
              f"at most {LONG} chunks": f"{LONG} 块以内",
              f"more than {LONG} chunks": f"超过 {LONG} 块"}


def shown(entry: dict[str, Any], threshold: float) -> str:
    """`22/110 (20.0%; 13.6 to 28.4)`, the way the README shows a rate."""
    flagged, files = entry[str(threshold)]["flagged"], entry["files"]
    low, high = wilson(flagged, files)
    return f"{flagged}/{files} ({100 * flagged / files:.1f}%; {100 * low:.1f} to {100 * high:.1f})"


def tables(found: dict[str, Any]) -> dict[str, str]:
    """For the report, in Chinese."""
    from eval.verify import table

    def lines(entries: dict[str, dict[str, Any]]) -> list[list[str]]:
        return [[IN_CHINESE.get(name, name), str(entry["files"]),
                 *(shown(entry, t).replace(" to ", "–").replace("; ", "，") for t in THRESHOLDS)]
                for name, entry in entries.items()]

    head = ("", "份数", *(f"阈值 {t} 被标记" for t in THRESHOLDS))
    seconds, chunks = found["seconds"], found["chunks"]
    return {
        "code_language": table(head, lines({**found["by_language"], "合计": found["all"]})),
        "code_python": table(head, lines(found["python_by_source"])),
        "code_length": table(head, lines(found["by_length"])),
        "code_time": table(("", "中位数", "九成以内", "最多"), [
            ("每份的秒数", *(f"{seconds[k]:.1f}" for k in ("median", "p90", "largest"))),
            ("每份的块数", f"{chunks['median']:g}", f"{chunks['p90']}", f"{chunks['largest']}")])}


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pick")
    commands.add_parser("score").add_argument("--minutes", type=float, default=8)
    args = parser.parse_args()
    if args.command == "pick":
        pick()
    else:
        score(args.minutes)


if __name__ == "__main__":
    main()
