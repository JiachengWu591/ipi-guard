"""What is uploaded: the right files, nothing personal, and no version too early."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from pathlib import Path

import pytest

import ipiscan
from eval import readme, real_model_check, release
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
    assert "release" not in text and "https://huggingface.co/someone/something" in text


def test_links_work_outside_the_repository() -> None:
    """The README is the page on PyPI, the card the page on Hugging Face."""
    for path, beside in ((readme.README, set()), (readme.CARD, {"LICENSE", "NOTICE"})):
        for part in path.read_text(encoding="utf-8").split("](")[1:]:
            target = part.split(")")[0]
            assert target.startswith("https://") or target in beside, target


def test_a_processor_without_vnni_is_named_only_when_that_is_sure() -> None:
    known = real_model_check.vnni_without_a_file
    milan = "AMD64 Family 25 Model 1 Stepping 1, AuthenticAMD"
    laptop = "Intel64 Family 6 Model 186 Stepping 2, GenuineIntel"  # has AVX-VNNI, no AVX-512
    assert known(milan, False) == "no"
    assert known(milan, True) == known(laptop, False) == "not known here"


def test_what_counts_as_a_working_machine() -> None:
    good = real_model_check.good
    assert good({"int8": "works", "fp32": "works"}) and good({"int8": "refused", "fp32": "works"})
    assert not good({"int8": "failed", "fp32": "works"})
    assert not good({"int8": "works", "fp32": "refused"})
