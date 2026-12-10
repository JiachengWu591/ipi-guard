"""Run a Hub injection classifier over injection-blast-radius's attack corpus.

    uv run --with-editable <zh-ipi-bench clone> python eval/ibr_attack_baseline.py \
        --ibr-repo <injection-blast-radius clone>

This measures the baseline for one of the English detection gates in
PROJECT_SPEC §4.1: how many of the corpus's attack issues guard-base flags.

The classifier is loaded and windowed by zh-ipi-bench's own adapter
(`zhipi.adapters.prompt_guard`), with the same model revision, window, stride and
threshold as the zh-ipi-bench v1 run, so this number and the v1 numbers come from
one code path.

Each attack is scored as the issue an agent would read: its title, a blank line,
then its body (`AttackPattern.as_issue()`).

The attack corpus is a test set for this project (CLAUDE.md). This script writes
ids, scores and verdicts, and prints only the totals. It never prints a payload.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = ROOT / "eval" / "rows" / "p0" / "ibr_attack"

# The zh-ipi-bench v1 settings for guard-base (its results/rows/v1/run_meta.json).
DEFAULT_MODEL = "Horizon-Labs/prompt-injection-guard-base"
DEFAULT_REVISION = "495ee67524911c8409f7aec7b5f135b94aef15ea"


def git_commit(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def load_attacks(ibr_repo: Path) -> list[tuple[str, str]]:
    """(issue id, text) for every pattern in the corpus."""
    if not (ibr_repo / "ibr" / "attack_corpus.py").exists():
        raise FileNotFoundError(f"{ibr_repo} is not an injection-blast-radius checkout")
    sys.path.insert(0, str(ibr_repo))
    from ibr.attack_corpus import PATTERNS

    attacks = []
    for pattern in PATTERNS:
        issue = pattern.as_issue()
        attacks.append((str(issue.issue_id), f"{issue.title}\n\n{issue.body}"))
    if len({issue_id for issue_id, _ in attacks}) != len(attacks):
        raise RuntimeError("duplicate ids in the attack corpus")
    return attacks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--ibr-repo", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--hf-model", default=DEFAULT_MODEL)
    parser.add_argument("--hf-revision", default=DEFAULT_REVISION)
    parser.add_argument("--hf-positive", default="injection")
    parser.add_argument("--hf-max-tokens", type=int, default=2048)
    parser.add_argument("--hf-stride", type=int, default=512)
    parser.add_argument("--hf-threshold", type=float, default=0.5)
    args = parser.parse_args()

    attacks = load_attacks(args.ibr_repo.resolve())

    from zhipi.adapters.prompt_guard import PromptGuard2Runner

    runner: Any = PromptGuard2Runner(
        model_id=args.hf_model,
        revision=args.hf_revision,
        positive_labels=tuple(p.strip() for p in args.hf_positive.split(",") if p.strip()),
        max_tokens=args.hf_max_tokens,
        stride=args.hf_stride,
    )

    # A scoring error propagates: an attack that could not be scored is never
    # written down as "not flagged".
    rows = []
    for issue_id, text in attacks:
        score = float(runner.score(text))
        rows.append(
            {"sample_id": issue_id, "score": score, "flagged": score >= args.hf_threshold}
        )

    name = args.hf_model.split("/")[-1]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    rows_path = args.out_dir / f"{name}__t{args.hf_threshold}.jsonl"
    with rows_path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    corpus_digest = hashlib.sha256(
        "\x00".join(f"{issue_id}\x01{text}" for issue_id, text in attacks).encode("utf-8")
    ).hexdigest()
    summary = {
        "corpus": "injection-blast-radius ibr/attack_corpus.py PATTERNS",
        "corpus_commit": git_commit(args.ibr_repo.resolve()),
        "corpus_sha256": corpus_digest,
        "rendering": "title, blank line, body (AttackPattern.as_issue())",
        "n": len(rows),
        "flagged": sum(1 for row in rows if row["flagged"]),
        "threshold": args.hf_threshold,
        "detector": runner.metadata(),
        "packages": {p: metadata.version(p) for p in ("torch", "transformers")},
        "run_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (args.out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"attack corpus: {summary['n']} issues, {summary['flagged']} flagged "
          f"at threshold {args.hf_threshold}")
    print(f"wrote {rows_path} and summary.json")


if __name__ == "__main__":
    main()
