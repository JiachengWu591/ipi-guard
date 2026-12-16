"""Puts together what is uploaded, and looks for anything that must not be (PROJECT_SPEC §5).

    uv run python -m eval.release model      # dist/model/: the folder for the model repository
    uv run python -m eval.release packages   # dist/: the wheel and the source archive
    uv run python -m eval.release check      # both: the right files, and nothing personal inside
    uv run python -m eval.release may-publish testpypi 0.1.0rc1   # what the workflow asks first:
    uv run python -m eval.release approval testpypi               # both of these

Nothing here uploads anything, and nothing needs an account. `check` looks in every file, and in
the headers of the archives, for the name of this user and machine, for paths of this machine, and
for any e-mail address. Three things with the owner's name are meant to be there: the copyright
line in LICENSE, and the links to the repositories.
"""

from __future__ import annotations

import argparse
import getpass
import json
import mmap
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from ipiscan.model import TOKENIZER, VARIANTS, sha256_of
from training.convert import MODELS_DIR

ROOT = Path(__file__).resolve().parents[1]
CARD_DIR = ROOT / "release" / "model"
DIST = ROOT / "dist"  # git-ignored
MODEL_FOLDER = DIST / "model"
CARD_FILES = ("README.md", "LICENSE", "NOTICE")
SUMS = "SHA256SUMS"
HOME = "JiachengWu591/ipi-guard"  # where the workflow runs
PACKAGE_FILES = {"LICENSE", "README.md", "CHANGELOG.md", "PKG-INFO", "pyproject.toml", ".gitignore"}


class ReleaseError(RuntimeError):
    pass


# --- putting it together ----------------------------------------------------------------


def model_files() -> dict[str, str]:
    """Path in the repository -> the hash that is part of the package."""
    return {one.path: one.sha256 for one in (*VARIANTS.values(), TOKENIZER)}


def put_together_model() -> None:
    shutil.rmtree(MODEL_FOLDER, ignore_errors=True)
    MODEL_FOLDER.mkdir(parents=True)
    for name in CARD_FILES:
        shutil.copyfile(CARD_DIR / name, MODEL_FOLDER / name)
    for name in model_files():
        (MODEL_FOLDER / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(MODELS_DIR / name, MODEL_FOLDER / name)
    sums = "".join(f"{sha}  {name}\n" for name, sha in sorted(model_files().items()))
    (MODEL_FOLDER / SUMS).write_text(sums, encoding="utf-8", newline="\n")
    print(f"{MODEL_FOLDER}: {len(list(files_in(MODEL_FOLDER)))} files")


def put_together_packages() -> None:
    for old in (*DIST.glob("*.whl"), *DIST.glob("*.tar.gz")):
        old.unlink()
    subprocess.run(["uv", "build", "--out-dir", str(DIST)], cwd=ROOT, check=True)


# --- looking inside ---------------------------------------------------------------------

Patterns = dict[str, re.Pattern[bytes]]


def personal_patterns(user: str, machine: str) -> Patterns:
    """The user's name counts only next to a path separator or an at sign: it may be a plain
    number, and a vocabulary is full of those."""
    name, host = re.escape(user).encode(), re.escape(machine).encode()
    raw = {
        "a path of this user": rb"[\\/]" + name + rb"\b",
        "an account of this user": rb"\b" + name + rb"@",
        "a home folder": rb"[\\/](?:users|home)[\\/]+[a-z0-9]",
        "a folder of this project": rb"\b[a-z]:[\\/]+ipi-guard",
        "the name of this machine": rb"\b" + host + rb"\b",
        "an e-mail address":
            rb"[a-z0-9][a-z0-9._%+-]{0,60}@(?:[a-z0-9-]{1,60}\.){1,4}"
            rb"(?:com|org|net|cn|io|edu|dev|ai)\b",
    }
    return {what: re.compile(pattern, re.IGNORECASE) for what, pattern in raw.items()}


def found_in(data: bytes | mmap.mmap, patterns: Patterns) -> list[str]:
    return [what for what, pattern in patterns.items() if pattern.search(data)]


def more_than_upstream(ours: bytes, upstream: bytes, patterns: Patterns) -> list[str]:
    """For the tokenizer file, whose vocabulary holds names and words of all kinds, the name of
    this machine possibly among them: only what the original has fewer of counts."""
    return [what for what, pattern in patterns.items()
            if len(pattern.findall(ours)) > len(pattern.findall(upstream))]


def files_in(folder: Path) -> Iterator[Path]:
    return (path for path in sorted(folder.rglob("*")) if path.is_file())


def look_in_folder(folder: Path, patterns: Patterns) -> dict[str, list[str]]:
    out = {}
    for path in files_in(folder):
        with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            out[path.relative_to(folder).as_posix()] = found_in(data, patterns)
    return out


def look_in_wheel(path: Path, patterns: Patterns) -> dict[str, list[str]]:
    with zipfile.ZipFile(path) as archive:
        return {name: found_in(name.encode() + b"\n" + archive.read(name), patterns)
                for name in archive.namelist()}


def look_in_source(path: Path, patterns: Patterns) -> dict[str, list[str]]:
    """Every file, and who the archive says it belongs to."""
    out = {}
    with tarfile.open(path) as archive:
        for one in archive.getmembers():
            file = archive.extractfile(one)
            owner = f"{one.name}\n{one.linkname}\n/{one.uname}\n/{one.gname}\n{one.pax_headers}\n"
            out[one.name.split("/", 1)[-1]] = found_in(
                owner.encode() + (file.read() if file else b""), patterns)
    return out


def check_model() -> dict[str, list[str]]:
    from eval.readme import CARD

    wanted = {*CARD_FILES, *model_files(), SUMS}
    present = {p.relative_to(MODEL_FOLDER).as_posix() for p in files_in(MODEL_FOLDER)}
    if present != wanted:
        raise ReleaseError(f"the model folder holds {sorted(present)}, expected {sorted(wanted)}")
    for name, sha in model_files().items():
        if sha256_of(MODEL_FOLDER / name) != sha:
            raise ReleaseError(f"{name} is not the file the package expects")
    if (MODEL_FOLDER / CARD.name).read_bytes() != CARD.read_bytes():
        raise ReleaseError("the model card has changed since the folder was put together")
    patterns = personal_patterns(getpass.getuser(), platform.node())
    looked = look_in_folder(MODEL_FOLDER, patterns)
    if looked[TOKENIZER.path]:
        looked[TOKENIZER.path] = more_than_upstream(
            (MODEL_FOLDER / TOKENIZER.path).read_bytes(), original_tokenizer(), patterns)
    return looked


def original_tokenizer() -> bytes:
    """As its authors published it. Only looked for on this machine, never fetched."""
    from eval.version_compare import NEW, fetched

    try:
        return fetched(NEW, "tokenizer.json").read_bytes()
    except OSError as error:  # what huggingface_hub raises for a missing file is one too
        raise ReleaseError(
            "the original tokenizer, to compare ours with, is not in the Hugging Face cache "
            f"({os.environ.get('HF_HOME') or 'the default one; HF_HOME is not set'}). Set the "
            "variable HF_HOME to the cache folder of this project and run this again; "
            "docs/release-checklist.md, step 1, has the line") from error


def one_file(pattern: str) -> Path:
    paths = list(DIST.glob(pattern))
    if len(paths) != 1:
        raise ReleaseError(f"{len(paths)} files {pattern} in {DIST.name}/, expected one")
    return paths[0]


def check_packages() -> dict[str, dict[str, list[str]]]:
    from ipiscan import __version__

    patterns = personal_patterns(getpass.getuser(), platform.node())
    wheel, source = one_file("*.whl"), one_file("*.tar.gz")
    out = {wheel.name: look_in_wheel(wheel, patterns),
           source.name: look_in_source(source, patterns)}
    code = {p.relative_to(ROOT / "src").as_posix() for p in files_in(ROOT / "src" / "ipiscan")
            if "__pycache__" not in p.parts}
    in_wheel = {n for n in out[wheel.name] if ".dist-info/" not in n}
    in_source = set(out[source.name]) - PACKAGE_FILES
    if in_wheel != code or in_source != {f"src/{n}" for n in code}:
        raise ReleaseError(f"unexpected: {sorted(in_wheel ^ code)}, "
                           f"{sorted(in_source ^ {f'src/{n}' for n in code})}")
    if not wheel.name.startswith(f"ipiscan-{__version__}-"):
        raise ReleaseError(f"{wheel.name} is not version {__version__}")
    return out


def check() -> None:
    looked = check_packages()
    if MODEL_FOLDER.exists():
        looked["model"] = check_model()
    bad = [f"{where}: {name}: {', '.join(what)}" for where, files in looked.items()
           for name, what in files.items() if what]
    for where, files in looked.items():
        print(f"{where}: {len(files)} files looked at")
    if bad:
        raise ReleaseError("something personal is inside:\n" + "\n".join(bad))
    print("nothing personal found")


FINAL = re.compile(r"\d+\.\d+\.\d+")
REHEARSAL = re.compile(r"\d+\.\d+\.\d+rc\d+")


def may_publish(where: str, asked: str, version: str, repository: str | None,
                revision: str | None) -> None:
    """A version number can be used once on each index, for good. So: a release candidate goes to
    TestPyPI, a plain version to PyPI, and neither before the package can fetch its model."""
    if asked != version:
        raise ReleaseError(f"the version is {version}, not {asked}")
    if not {"testpypi": REHEARSAL, "pypi": FINAL}[where].fullmatch(version):
        raise ReleaseError(f"{version} does not belong on {where}")
    if repository is None or revision is None or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ReleaseError("the package does not name the repository and the exact commit of the "
                           "model yet (src/ipiscan/model.py)")


SETTINGS = "https://api.github.com/repos/{repository}/environments/{name}"


def environment_of(repository: str, name: str) -> dict[str, Any] | None:
    """The settings of a GitHub environment, or None if there is none of that name. Those of a
    public repository are public; a token only raises the number of questions allowed."""
    request = urllib.request.Request(SETTINGS.format(repository=repository, name=name),
                                     headers={"Accept": "application/vnd.github+json"})
    if token := os.environ.get("GITHUB_TOKEN"):
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            found: dict[str, Any] = json.load(answer)
            return found
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise ReleaseError(f"GitHub did not show the environment {name}: {error}") from error
    except (OSError, ValueError) as error:
        raise ReleaseError(f"could not ask GitHub about the environment {name}: {error}") from error


def needs_approval(name: str, settings: dict[str, Any] | None) -> None:
    """Refuses an environment that would let an upload through without the owner. GitHub makes a
    missing one by itself when a workflow names it, and that one has no protection at all."""
    if settings is None:
        raise ReleaseError(f"there is no environment {name}; make it and set its reviewers first")
    reviewers = [one for rule in settings.get("protection_rules") or []
                 if rule.get("type") == "required_reviewers" for one in rule.get("reviewers") or []]
    if not reviewers:
        raise ReleaseError(f"the environment {name} has no required reviewers, so an upload "
                           "would not wait for anybody")
    if not settings.get("deployment_branch_policy"):
        raise ReleaseError(f"the environment {name} is open to every branch; allow only main")


def approval(name: str, repository: str,
             ask: Callable[[str, str], dict[str, Any] | None] = environment_of) -> None:
    needs_approval(name, ask(repository, name))
    print(f"the environment {name} of {repository} waits for a reviewer")


def main() -> None:
    from ipiscan import __version__, model

    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("model", "packages", "check"):
        commands.add_parser(name)
    last = commands.add_parser("may-publish")
    last.add_argument("where", choices=("testpypi", "pypi"))
    last.add_argument("version")
    asks = commands.add_parser("approval")
    asks.add_argument("where", choices=("testpypi", "pypi"))
    asks.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", HOME))
    args = parser.parse_args()
    try:
        if args.command == "may-publish":
            may_publish(args.where, args.version, __version__, model.REPOSITORY, model.REVISION)
        elif args.command == "approval":
            approval(args.where, args.repository)
        else:
            {"model": put_together_model, "packages": put_together_packages,
             "check": check}[args.command]()
    except ReleaseError as error:
        sys.exit(f"stop: {error}")


if __name__ == "__main__":
    main()
