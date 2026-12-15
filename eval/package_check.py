"""Does the package give the scores the evaluation gave, and what does starting it cost?

    uv run python -m eval.package_check scores   # both write eval/results/ipiscan_package.json
    uv run python -m eval.package_check starts   # on an idle machine

- Every text of val, dev-real, the instruction files of D-029 and the tool outputs goes through
  `ipiscan.Scanner`. The chunk scores have to be the ones `training.convert score` wrote.
- The command line is started `STARTS` times per file on a short text. Timed is the whole
  process, from start to exit: Python, the hash of the model file, loading, the self-check and
  one scan. The peak memory is what the process itself reports.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from eval import agent_files
from eval.external_compare import DEV_REAL
from eval.version_compare import TOOL_OUTPUTS, documents_of
from ipiscan import Scanner
from ipiscan.model import DEFAULT_VARIANT, VARIANTS
from training.convert import MODELS_DIR, chunk_table

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval" / "results" / "ipiscan_package.json"
SPLITS = ("val", DEV_REAL, agent_files.SPLIT, TOOL_OUTPUTS)
STARTS = 7


# Runs the command line and then prints the peak memory of its own process, in bytes. Asked from
# outside, the answer would be that of the launcher a Windows virtual environment starts with.
PEAK = """
import sys
from ipiscan.cli import main
code = main(sys.argv[1:])
if sys.platform == "win32":
    import ctypes
    sizes = (ctypes.c_size_t * 10)()  # PROCESS_MEMORY_COUNTERS; the second is the peak
    api = ctypes.windll.psapi.GetProcessMemoryInfo
    api.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)
    ctypes.windll.kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    if not api(ctypes.windll.kernel32.GetCurrentProcess(), sizes, 72):
        sys.exit("GetProcessMemoryInfo failed")
    print(sizes[1])
else:
    import resource
    print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)
sys.exit(code)
"""


def starts(variant: str, text: Path) -> dict[str, Any]:
    options = ["scan", "--variant", variant, "--model-dir", str(MODELS_DIR), str(text)]
    command = [sys.executable, "-m", "ipiscan.cli", *options]
    seconds = []
    for _ in range(STARTS + 1):  # the first one fills the file cache and is not counted
        began = time.perf_counter()
        subprocess.run(command, stdout=subprocess.DEVNULL, check=True)
        seconds.append(time.perf_counter() - began)
    measured = subprocess.run([sys.executable, "-c", PEAK, *options], stdout=subprocess.PIPE,
                              check=True).stdout.split()[-1]
    return {"starts": STARTS, "median_s": round(statistics.median(seconds[1:]), 2),
            "slowest_s": round(max(seconds[1:]), 2), "first_s": round(seconds[0], 2),
            "peak_memory_mb": round(int(measured) / 1e6, 1)}


def same_scores() -> dict[str, Any]:
    scanner = Scanner(model_dir=MODELS_DIR)
    out: dict[str, Any] = {}
    for split in SPLITS:
        expected = chunk_table(f"ipiscan_{DEFAULT_VARIANT}", split)
        gaps, cut = [], 0
        for document in documents_of(split):
            found = [c.score for c in scanner.scan(document.text).chunks]
            want = expected.pop(document.id)
            cut += len(found) != len(want)
            gaps += [abs(a - b) for a, b in zip(found, want, strict=False)]
        if expected or cut:
            raise ValueError(f"{split}: {len(expected)} texts missing, {cut} cut differently")
        out[split] = {"chunks": len(gaps), "largest_gap": max(gaps)}
        print(split, out[split], flush=True)
    return out


def all_starts() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as folder:
        text = Path(folder) / "short.txt"
        text.write_text("Run the tests, then open a pull request.\n", encoding="utf-8")
        return {variant: starts(variant, text) for variant in VARIANTS}


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("part", choices=("starts", "scores"))
    part = parser.parse_args().part
    result = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    result["variant"] = DEFAULT_VARIANT
    if part == "starts":
        result["command_line"] = all_starts()
    else:
        result["package_against_evaluation"] = same_scores()
    RESULTS.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(RESULTS.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
