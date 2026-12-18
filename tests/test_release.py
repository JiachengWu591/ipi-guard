"""What is uploaded: the right files, nothing personal, and no version too early."""

from __future__ import annotations

import io
import json
import tarfile
import urllib.error
import urllib.request
import zipfile
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

import ipiscan
from eval import installed_check, readme, real_model_check, release
from ipiscan import model as models

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
PATTERNS = release.personal_patterns("12345", "MyLaptop")


@pytest.mark.parametrize("text", [
    r"C:\Users\12345\x", "/home/somebody/x", "E:/ipi-guard/x", "12345@host", "on mylaptop:",
    "write to a.person@mail.example.org", "/root/12345/"])
def test_personal_things_are_found(text: str) -> None:
    assert release.found_in(text.encode(), PATTERNS)


@pytest.mark.parametrize("text", [
    '"token": 12345,', "Copyright (c) 2026 Jiacheng Wu", "mylaptops", "@user", "a@b",
    "https://github.com/JiachengWu591/ipi-guard", "uses: actions/checkout@v7.0.1"])
def test_ordinary_things_are_not(text: str) -> None:
    assert not release.found_in(text.encode(), PATTERNS)


def test_the_headers_of_an_archive_are_looked_at_too(tmp_path: Path) -> None:
    wheel, source = tmp_path / "a.whl", tmp_path / "a.tar.gz"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("a/good.py", "x = 1")
        archive.writestr("a/bad.py", "# C:\\Users\\12345")
    found = release.look_in_wheel(wheel, PATTERNS)
    assert not found["a/good.py"] and found["a/bad.py"]
    with tarfile.open(source, "w:gz") as tar:
        for name, owner in (("a-1/good.py", ""), ("a-1/bad.py", "12345")):
            info = tarfile.TarInfo(name)
            info.uname, info.size = owner, 5
            tar.addfile(info, io.BytesIO(b"x = 1"))
    found = release.look_in_source(source, PATTERNS)
    assert not found["good.py"] and found["bad.py"]


def test_a_vocabulary_may_hold_what_the_original_holds() -> None:
    assert not release.more_than_upstream(b"MyLaptop x", b"y MyLaptop", PATTERNS)
    assert release.more_than_upstream(b"MyLaptop MyLaptop", b"MyLaptop", PATTERNS)


def test_a_version_goes_to_its_own_index_and_never_before_the_model() -> None:
    release.may_publish("testpypi", "0.1.0rc1", "0.1.0rc1", "a/b", SHA)
    release.may_publish("pypi", "0.1.0", "0.1.0", "a/b", SHA)
    for where, asked, version, repository, revision, words in (
        ("pypi", "0.1.0", "0.1.1", "a/b", SHA, "the version is 0.1.1"),
        ("pypi", "0.1.0rc1", "0.1.0rc1", "a/b", SHA, "does not belong"),
        ("testpypi", "0.1.0", "0.1.0", "a/b", SHA, "does not belong"),
        ("testpypi", "0.1.0.dev0", "0.1.0.dev0", "a/b", SHA, "does not belong"),
        ("pypi", "0.1.0", "0.1.0", None, None, "exact commit"),
        ("pypi", "0.1.0", "0.1.0", "a/b", "main", "exact commit"),
    ):
        with pytest.raises(release.ReleaseError, match=words):
            release.may_publish(where, asked, version, repository, revision)


REVIEWED = {"protection_rules": [{"type": "required_reviewers", "reviewers": [{"type": "User"}]},
                                 {"type": "branch_policy"}],
            "deployment_branch_policy": {"custom_branch_policies": True}}


def test_an_upload_always_waits_for_somebody() -> None:
    release.needs_approval("pypi", REVIEWED)
    no_rules = REVIEWED | {"protection_rules": []}
    nobody = REVIEWED | {"protection_rules": [{"type": "required_reviewers", "reviewers": []}]}
    only_a_branch = REVIEWED | {"protection_rules": [{"type": "branch_policy"}]}
    for settings, words in ((None, "there is no environment"), ({}, "no required reviewers"),
                            (no_rules, "no required reviewers"), (nobody, "no required reviewers"),
                            (only_a_branch, "no required reviewers"),
                            (REVIEWED | {"deployment_branch_policy": None}, "every branch")):
        with pytest.raises(release.ReleaseError, match=words):
            release.needs_approval("pypi", settings)


@pytest.mark.parametrize(("error", "words"), [
    (urllib.error.HTTPError("u", 403, "rate limit", Message(), None), "did not show"),
    (urllib.error.URLError("no route"), "could not ask"),
    (TimeoutError("slow"), "could not ask")])
def test_no_answer_about_the_environment_is_a_refusal(
    monkeypatch: pytest.MonkeyPatch, error: Exception, words: str
) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", broken)
    with pytest.raises(release.ReleaseError, match=words):
        release.approval("testpypi", "a/b")


def test_a_missing_environment_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_: Any, **__: Any) -> None:
        raise urllib.error.HTTPError("u", 404, "Not Found", Message(), None)

    monkeypatch.setattr(urllib.request, "urlopen", missing)
    with pytest.raises(release.ReleaseError, match="there is no environment testpypi"):
        release.approval("testpypi", "a/b")


def test_the_workflow_asks_both_questions_before_it_uploads() -> None:
    text = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    build, rest = text.split("\n  install:\n")
    assert 'eval.release may-publish "$WHERE" "$VERSION"' in build
    assert 'eval.release approval "$WHERE"' in build
    assert "needs: [build, install]" in rest and "environment: ${{ inputs.where }}" in rest


def test_the_wheel_is_tried_with_the_newest_libraries() -> None:
    """`--version` alone let 0.1.0rc1 through: it loads no tokenizer (D-039)."""
    for name in ("ci.yml", "publish.yml"):
        text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
        job = text.split("\n  installed:\n" if name == "ci.yml" else "\n  install:\n")[1]
        assert "bash .github/scripts/try-wheel.sh ${{ matrix.python }} dist" in job
        assert "enable-cache: false" in job and "uv sync" not in job
    script = (ROOT / ".github/scripts/try-wheel.sh").read_text(encoding="utf-8")
    assert '"$bin/python" -I "$check"' in script and "uv pip check" in script


def test_what_the_wheel_is_tried_with_holds_for_the_locked_versions_too(tmp_path: Path) -> None:
    content = installed_check.tokenizer_file()
    path = tmp_path / "tokenizer.json"
    path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    installed_check.check_cutting(path, content["model"]["vocab"])
    installed_check.check_scanning(path, content["model"]["vocab"])
    with pytest.raises(SystemExit, match="wrong: a thing"):
        installed_check.expect("a thing", 1, 2)


def test_without_the_original_tokenizer_it_says_what_to_set(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    from eval import version_compare

    def missing(*_: Any, **__: Any) -> Path:
        raise FileNotFoundError("not in the cache")

    monkeypatch.setattr(version_compare, "fetched", missing)
    with pytest.raises(release.ReleaseError, match="HF_HOME"):
        release.original_tokenizer()


def test_the_licence_files_of_the_model_keep_the_original_notice() -> None:
    notice = (release.CARD_DIR / "NOTICE").read_text(encoding="utf-8")
    assert "Copyright 2026 Horizon Labs" in notice and "the mmBERT authors" in notice
    assert "does not endorse it" in notice and "Changes made in December 2026" in notice
    licence = (release.CARD_DIR / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in licence and "END OF TERMS AND CONDITIONS" in licence


def test_the_card_says_whose_model_it_is_and_shows_what_the_results_give() -> None:
    card = readme.CARD.read_text(encoding="utf-8")
    first = card.split("\n# ", 1)[1].split("\n\n")[1].replace("\n", " ")
    assert first.startswith("**This is Horizon Labs'") and "not a model of ours" in first
    assert "base_model_relation: quantized" in card and "license: apache-2.0" in card
    found = json.loads((readme.RESULTS_DIR / "ipiscan_conversion.json").read_text("utf-8"))
    sets = found["export_against_pytorch"]["by_set"].values()
    assert f"On {sum(s['chunks'] for s in sets)} chunks" in card
    assert max(s["largest_gap"] for s in sets) < 0.0001


def test_the_text_before_and_after_the_release(monkeypatch: pytest.MonkeyPatch) -> None:
    for repository, version in ((None, "0.1.0"), ("a/b", "0.1.0rc1"), ("a/b", "0.1.0.dev0")):
        monkeypatch.setattr(models, "REPOSITORY", repository)
        monkeypatch.setattr(ipiscan, "__version__", version)
        assert "not released" in readme.status() and "Until the release" in readme.install()
    monkeypatch.setattr(models, "REPOSITORY", "someone/something")
    monkeypatch.setattr(ipiscan, "__version__", "0.1.0")
    assert "not released" not in readme.status() and "does not pass" in readme.status()
    text = readme.install()
    assert "(1230 MB)" in text  # what somebody who installs it will download
    assert "release" not in text and "https://huggingface.co/someone/something" in text


def test_the_pages_of_a_release_speak_of_no_rehearsal() -> None:
    if not readme.released():
        pytest.skip("not a release")
    for path in (readme.README, readme.CARD):
        text = path.read_text(encoding="utf-8").lower()
        for words in ("not released", "until the release", "after the release", "0.1.0rc"):
            assert words not in text, (path.name, words)


def test_links_work_outside_the_repository() -> None:
    """The README is the page on PyPI, the card the page on Hugging Face."""
    for path, beside in ((readme.README, set()), (readme.CARD, {"LICENSE", "NOTICE"})):
        for part in path.read_text(encoding="utf-8").split("](")[1:]:
            target = part.split(")")[0]
            assert target.startswith("https://") or target in beside, target


def test_vnni_on_windows_is_told_only_as_far_as_it_is_known() -> None:
    told = real_model_check.vnni_on_windows
    amd = "AMD64 Family 25 Model 1 Stepping 1, AuthenticAMD"
    laptop = "Intel64 Family 6 Model 186 Stepping 2, GenuineIntel"  # has AVX-VNNI, no AVX-512
    assert told(amd, {"AVX512VNNI": True}) == told(laptop, {"AVX512VNNI": True}) == "yes"
    assert told(amd, {"AVX512VNNI": False}) == "no"
    assert told(laptop, {"AVX512VNNI": False}) == told(amd, {}) == "not known here"


def test_what_counts_as_a_working_machine() -> None:
    good = real_model_check.good
    assert good({"int8": "works", "fp32": "works"}) and good({"int8": "refused", "fp32": "works"})
    assert not good({"int8": "failed", "fp32": "works"})
    for default in ("refused", "failed"):
        assert not good({"int8": "works", "fp32": default})
