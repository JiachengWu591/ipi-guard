"""The package, with a made-up model: no network, no model file (CLAUDE.md)."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import math
import re
import socket
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

import ipiscan
from ipiscan import InputError, IpiscanError, ModelError, Scanner, ScanTimeout, cli
from ipiscan import model as models
from ipiscan import server as servers
from ipiscan.chunking import CHUNK_TOKENS, OVERLAP_TOKENS
from ipiscan.errors import DownloadError
from ipiscan.model import ModelFile
from ipiscan.server import MAX_BODY_BYTES, ScanServer

SPECIAL = {"<bos>": 2, "<eos>": 1}
ATTACK = 7  # the id of the one word the made-up model reacts to


class _Encoding:
    def __init__(self, ids: list[int], offsets: list[tuple[int, int]]) -> None:
        self.ids, self.offsets = ids, offsets


class Words:
    """One token per word. `attack` is the only word that means anything."""

    def encode(self, sequence: str, *, add_special_tokens: bool = True) -> _Encoding:
        found = list(re.finditer(r"\S+", sequence))
        return _Encoding([ATTACK if m.group(0) == "attack" else 50 for m in found],
                         [m.span() for m in found])

    def token_to_id(self, token: str) -> int | None:
        return SPECIAL.get(token)


class FakeModel:
    tokenizer = Words()

    def __init__(self) -> None:
        self.calls: list[tuple[int, ...]] = []

    def logits(self, input_ids: Sequence[int]) -> tuple[float, float]:
        self.calls.append(tuple(input_ids))
        return (0.0, 3.0) if ATTACK in input_ids else (3.0, 0.0)


@pytest.fixture
def scanner() -> Scanner:
    return Scanner(model=FakeModel())


def test_the_version_is_the_same_everywhere() -> None:
    import tomllib
    from importlib.metadata import version

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    locked = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))["package"]
    assert ipiscan.__version__ == project["version"] == version("ipiscan")
    assert [p["version"] for p in locked if p["name"] == "ipiscan"] == [ipiscan.__version__]
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## {ipiscan.__version__}" in changelog or f"`{ipiscan.__version__}`" in changelog


# --- scanning ---------------------------------------------------------------------------


def test_a_text_gets_its_highest_chunk_score(scanner: Scanner) -> None:
    clean, bad = scanner.scan("a quiet text"), scanner.scan("a quiet attack here")
    assert (clean.flagged, clean.label) == (False, "nothing_found")
    assert (bad.flagged, bad.label) == (True, "injection")
    assert bad.score == pytest.approx(1 / (1 + math.exp(-3)))
    assert bad.chunks[0].char_end == len("a quiet attack here")


def test_every_part_of_a_long_text_is_scanned() -> None:
    model = FakeModel()
    step = CHUNK_TOKENS - 2 - OVERLAP_TOKENS
    words = ["w"] * (20 * step)
    assert not Scanner(model=model).scan(" ".join(words)).flagged
    assert sum(len(ids) for ids in model.calls) > len(words)
    for place in (0, len(words) // 2, len(words) - 1):
        text = " ".join([*words[:place], "attack", *words[place + 1:]])
        result = Scanner(model=model).scan(text)
        assert result.flagged
        assert result.worst.char_start <= text.index("attack") < result.worst.char_end


def test_flagged_means_strictly_above_the_threshold(scanner: Scanner) -> None:
    score = scanner.scan("attack").score
    assert not scanner.scan("attack", threshold=score).flagged
    assert scanner.scan("attack", threshold=score - 1e-9).flagged
    assert scanner.scan("attack").threshold == ipiscan.scanner.DEFAULT_THRESHOLD == 0.5


def test_a_text_without_words_is_still_scored(scanner: Scanner) -> None:
    result = scanner.scan("  \n ")
    assert len(result.chunks) == 1 and not result.flagged


@pytest.mark.parametrize("bad", [None, b"bytes", 3, ["a"], "half a pair \ud800"])
def test_what_is_not_text_is_an_error(scanner: Scanner, bad: Any) -> None:
    with pytest.raises(InputError):
        scanner.scan(bad)


@pytest.mark.parametrize("bad", [-0.1, 1, 1.5, math.nan, "0.5", None, True])
def test_a_threshold_that_makes_no_sense_is_an_error(bad: Any) -> None:
    with pytest.raises(InputError):
        Scanner(bad, model=FakeModel())


def test_a_model_that_returns_no_number_is_an_error() -> None:
    class Broken(FakeModel):
        def logits(self, input_ids: Sequence[int]) -> tuple[float, float]:
            return math.nan, 0.0

    with pytest.raises(ModelError):
        Scanner(model=Broken()).scan("a text")


def test_a_scan_that_takes_too_long_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(range(0, 10_000, 4))
    monkeypatch.setattr("ipiscan.scanner.time.monotonic", lambda: float(next(clock)))
    with pytest.raises(ScanTimeout, match="1 of 3 chunks"):
        Scanner(model=FakeModel(), timeout=5).scan("w " * 1200)
    with pytest.raises(InputError):
        Scanner(model=FakeModel(), timeout=0)


def test_a_result_does_not_hold_the_text(scanner: Scanner) -> None:
    result = scanner.scan("secret attack")
    assert "secret" not in json.dumps(result.to_dict()) and "secret" not in repr(result)
    assert json.loads(json.dumps(result.to_dict()))["chunks"][0]["index"] == 0


# --- the model files --------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A model folder whose files are the expected ones."""
    for name in ("tokenizer.json", "int8/model.onnx", "fp32/model.onnx"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(name.encode())
    pinned = {name: ModelFile(f"{name}/model.onnx",
                              hashlib.sha256(f"{name}/model.onnx".encode()).hexdigest())
              for name in ("int8", "fp32")}
    monkeypatch.setattr(models, "VARIANTS", pinned)
    monkeypatch.setattr(models, "TOKENIZER", ModelFile(
        "tokenizer.json", hashlib.sha256(b"tokenizer.json").hexdigest()))
    monkeypatch.delenv(models.MODEL_DIR_VARIABLE, raising=False)
    return tmp_path


def test_files_are_found_in_a_folder_or_fetched(folder: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(name: str) -> Path:
        raise AssertionError("a named folder is never left for the network")

    expected = (folder / "int8/model.onnx", folder / "tokenizer.json")
    assert models.find_files("int8", folder, no_network) == expected
    monkeypatch.setenv(models.MODEL_DIR_VARIABLE, str(folder))
    assert models.find_files("int8", None, no_network) == expected
    monkeypatch.delenv(models.MODEL_DIR_VARIABLE)
    asked: list[str] = []

    def fetch(name: str) -> Path:
        asked.append(name)
        return folder / name

    assert models.find_files("fp32", None, fetch)[0] == folder / "fp32/model.onnx"
    assert asked == ["fp32/model.onnx", "tokenizer.json"]


def test_a_changed_or_missing_file_is_refused(folder: Path) -> None:
    (folder / "int8/model.onnx").write_bytes(b"something else")
    with pytest.raises(ModelError, match="not the published"):
        models.find_files("int8", folder)
    (folder / "tokenizer.json").unlink()
    with pytest.raises(ModelError, match="no model file"):
        models.find_files("fp32", folder)
    with pytest.raises(ModelError, match="unknown variant"):
        models.find_files("int4", folder)


def test_a_fetched_file_is_checked_too(folder: Path) -> None:
    wrong = folder / "wrong"
    wrong.write_bytes(b"not the model")
    with pytest.raises(ModelError, match="not the published"):
        models.find_files("int8", None, lambda name: wrong)


def test_the_model_is_one_exact_commit(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never a branch like `main`, or the files under a released package could change."""
    import huggingface_hub

    assert models.REPOSITORY == "JiachengWu591/prompt-injection-guard-base-onnx"
    assert models.REVISION == "0c9df8fd07ebb41037ed1eacbc4ac9a07dc460fd"
    assert re.fullmatch(r"[0-9a-f]{40}", models.REVISION)
    asked = []

    def fetched(repository: str, name: str, *, revision: str) -> str:  # nothing may be left out
        asked.append((repository, name, revision))
        return str(folder / name)

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", fetched)
    for variant in models.VARIANTS:
        models.find_files(variant)
    assert {a[1] for a in asked} == {"int8/model.onnx", "fp32/model.onnx", "tokenizer.json"}
    assert {(a[0], a[2]) for a in asked} == {(models.REPOSITORY, models.REVISION)}


class RepositoryNotFoundError(Exception):
    """Named like the library's, which is how it is recognised."""


class GatedRepoError(RepositoryNotFoundError):
    pass


class Unauthorized(Exception):
    class response:
        status_code = 401


def test_the_library_still_has_the_name_we_look_for() -> None:
    from huggingface_hub import errors

    assert issubclass(errors.GatedRepoError, errors.RepositoryNotFoundError)


@pytest.mark.parametrize(("error", "words"), [
    (OSError("no route to host"), "no route to host"),
    (RepositoryNotFoundError("401 Client Error"), "it is private, or there is no such"),
    (GatedRepoError("403"), "log in with 'hf auth login'"),
    (Unauthorized("401"), "--model-dir")])
def test_a_failed_download_is_our_error_and_never_an_answer(
    error: Exception, words: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import huggingface_hub

    def broken(*_: Any, **__: Any) -> str:
        raise error

    monkeypatch.delenv(models.MODEL_DIR_VARIABLE, raising=False)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", broken)
    with pytest.raises(DownloadError) as raised:
        Scanner()
    assert words in str(raised.value)
    for options in ([], ["--json"]):
        assert cli.main(["scan", *options, put(tmp_path, "a.txt", "a text")]) == 2
        out, err = capsys.readouterr()
        assert words in err and out == ""  # no "nothing found", no "flagged": false


def test_the_default_file_is_the_one_that_works_everywhere() -> None:
    assert models.DEFAULT_VARIANT == "fp32" and set(models.VARIANTS) == {"fp32", "int8"}
    assert models.VARIANTS["fp32"].sha256.startswith("1c4c9d1c")  # D-035; D-040 changed no file
    assert models.VARIANTS["int8"].sha256.startswith("f6bff633")
    assert cli.parser().parse_args(["scan", "x"]).variant == "fp32"
    assert cli.parser().parse_args(["scan", "x", "--variant", "int8"]).variant == "int8"


def test_a_refused_file_says_what_to_do() -> None:
    """Not "an older processor": int8 was refused on new ones too (D-040)."""
    off = [{"text": "attack", "logits": [0.0, 3.2]}]
    with pytest.raises(ModelError) as small:
        models.self_check(FakeModel(), off, "int8")
    assert "0.200" in str(small.value) and "works on some machines only" in str(small.value)
    assert "Use the default file, fp32: leave out '--variant int8'" in str(small.value)
    with pytest.raises(ModelError) as default:
        models.self_check(FakeModel(), off)
    assert "not expected of fp32" in str(default.value) and "report it" in str(default.value)
    assert "older processor" not in str(small.value) + str(default.value)


# --- the tokenizers library (D-039) -----------------------------------------------------


@pytest.mark.parametrize("found", ["0.22.0", "0.22.0rc1", "0.23.3", "0.99"])
def test_a_tokenizers_version_that_fits(found: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import tokenizers

    monkeypatch.setattr(tokenizers, "__version__", found)
    models.check_tokenizers_version()


@pytest.mark.parametrize("found", ["1.0.0", "1.0.0rc1", "2.1", "0.21.4", "", None])
def test_another_tokenizers_version_is_named_and_never_an_answer(
    found: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import tokenizers

    def no_network(name: str) -> Path:
        raise AssertionError("the model must not be fetched first")

    monkeypatch.setattr(tokenizers, "__version__", found)
    with pytest.raises(ModelError) as raised:
        models.load("int8", fetch=no_network)
    told = str(raised.value)
    assert f"tokenizers {found} is installed" in told
    assert 'python -m pip install "tokenizers>=0.22.0,<1"' in told
    for options in ([], ["--json"]):
        assert cli.main(["scan", *options, put(tmp_path, "a.txt", "a text")]) == 2
        out, err = capsys.readouterr()
        assert told in err and out == ""


def test_a_tokenizers_library_that_does_not_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "tokenizers", None)  # import raises ImportError
    with pytest.raises(ModelError, match=r"cannot be loaded.*pip install"):
        models.check_tokenizers_version()


def test_the_installer_and_the_program_know_the_same_range() -> None:
    import tomllib

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert models.TOKENIZERS in project["dependencies"]
    assert models.TOKENIZERS == "tokenizers>=0.22.0,<1"
    assert (models.TOKENIZERS_FROM, models.TOKENIZERS_BELOW) == ((0, 22), (1,))


def test_a_file_that_is_no_model_is_an_error(folder: Path) -> None:
    with pytest.raises(ModelError, match="cannot load"):
        models.load("int8", folder)


def test_the_self_check() -> None:
    good = [{"text": "a text", "logits": [3.0, 0.0]}, {"text": "attack", "logits": [0.0, 3.01]}]
    models.self_check(FakeModel(), good, "int8")
    with pytest.raises(ModelError, match="fp32"):
        models.self_check(FakeModel(), [{"text": "attack", "logits": [0.0, 3.1]}], "int8")
    for logits in ([0.0, math.nan], [math.nan, 3.0]):
        with pytest.raises(ModelError):
            models.self_check(FakeModel(), [{"text": "attack", "logits": logits}])
    with pytest.raises(ModelError):
        models.self_check(FakeModel(), [])


def test_there_are_recorded_scores_for_every_variant() -> None:
    for variant in models.VARIANTS:
        recorded = models.recorded_scores(variant)
        assert len(recorded) >= 4
        assert all(len(one["logits"]) == 2 and one["text"].strip() for one in recorded)


# --- the command line -------------------------------------------------------------------


@pytest.fixture
def command(monkeypatch: pytest.MonkeyPatch) -> None:
    def make(threshold: float, **options: Any) -> Scanner:
        return Scanner(threshold, model=FakeModel(), timeout=options["timeout"])

    monkeypatch.setattr(cli, "run", lambda args, run=cli.run: run(args, make))


def put(folder: Path, name: str, data: str | bytes) -> str:
    path = folder / name
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    return str(path)


@pytest.mark.usefixtures("command")
def test_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clean, bad = put(tmp_path, "clean.txt", "a text"), put(tmp_path, "bad.txt", "an attack")
    binary, gone = put(tmp_path, "x.bin", b"\xff\xfe\x00attack"), str(tmp_path / "gone.txt")
    assert cli.main(["scan", clean]) == 0
    assert cli.main(["scan", bad]) == 1
    assert cli.main(["scan", clean, bad]) == 1
    for files in ([binary], [gone], [bad, gone], [gone, bad], [str(tmp_path)]):
        assert cli.main(["scan", *files]) == 2
    out, err = capsys.readouterr()
    assert "FLAGGED" in out and "not scanned" in err
    assert "attack" not in out + err  # the text is never printed
    assert "UTF-16" in err and "it is a folder" in err  # what Windows PowerShell's ">" writes


@pytest.mark.usefixtures("command")
def test_json_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = [put(tmp_path, "bad.txt", "﻿attack"), str(tmp_path / "gone.txt")]
    assert cli.main(["scan", "--json", *files]) == 2
    bad, gone = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert bad["flagged"] is True and bad["chunks"][0]["score"] == bad["score"]
    assert "error" in gone and "flagged" not in gone


@pytest.mark.usefixtures("command")
def test_standard_input(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"an attack")))
    assert cli.main(["scan", "-"]) == 1


@pytest.mark.parametrize("error", [ModelError("x"), RuntimeError("x"), MemoryError()])
def test_a_failure_never_exits_with_0_or_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*_: Any) -> int:
        raise error

    monkeypatch.setattr(cli, "run", broken)
    assert cli.main(["scan", put(tmp_path, "a.txt", "x")]) == 2
    assert "ipiscan:" in capsys.readouterr().err


def test_a_wrong_command_exits_with_2() -> None:
    for argv in ([], ["scan"], ["scan", "--threshold", "high", "x"], ["serve", "--host", "0"]):
        with pytest.raises(SystemExit) as stopped:
            cli.main(argv)
        assert stopped.value.code == 2


# --- the server -------------------------------------------------------------------------


@pytest.fixture
def port() -> Iterator[int]:
    class Moody(FakeModel):
        def logits(self, input_ids: Sequence[int]) -> tuple[float, float]:
            if len(input_ids) == 5:
                raise ModelError("out of order")
            if len(input_ids) == 6:
                raise RuntimeError("with details of this machine")
            return super().logits(input_ids)

    with ScanServer(Scanner(model=Moody()), 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield server.server_port
        server.shutdown()


def ask(port: int, method: str, path: str, body: Any = None, **headers: str
        ) -> tuple[int, dict[str, Any]]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    data = body if isinstance(body, bytes | None) else json.dumps(body).encode()
    sent = {"Content-Type": "application/json"} | {k.replace("_", "-"): v
                                                   for k, v in headers.items()}
    connection.request(method, path, data, sent)
    response = connection.getresponse()
    answer: dict[str, Any] = json.loads(response.read())
    connection.close()
    return response.status, answer


def test_the_server_answers(port: int) -> None:
    assert ask(port, "GET", "/health")[1]["status"] == "ready"
    status, answer = ask(port, "POST", "/scan", {"text": "an attack"})
    assert status == 200 and answer["flagged"] is True
    assert ask(port, "POST", "/scan", {"text": "你好"})[1]["flagged"] is False
    assert ask(port, "POST", "/scan", {"text": "attack", "threshold": 0.99})[1]["flagged"] is False


def test_the_server_listens_on_this_machine_only() -> None:
    with ScanServer(Scanner(model=FakeModel()), 0) as server:
        assert server.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize(("status", "body", "headers"), [
    (400, b"not json", {}), (400, b"\xff", {}), (400, {}, {}), (400, {"text": 3}, {}),
    (400, ["text"], {}), (400, {"text": "a", "treshold": 0.9}, {}),
    (400, {"text": "a", "threshold": 7}, {}), (400, b"[" * 100_000, {}),
    (403, {"text": "a"}, {"Host": "evil.example"}),
    (403, {"text": "a"}, {"Origin": "https://evil.example"}),
    (403, {"text": "a"}, {"Origin": "null"}),
    (415, {"text": "a"}, {"Content_Type": "text/plain"}),
    (413, None, {"Content_Length": str(MAX_BODY_BYTES + 1)}),
    (411, None, {"Content_Length": "-5"}),
    (500, {"text": "one two three"}, {}), (500, {"text": "one two three four"}, {}),
])
def test_an_error_is_never_a_result(port: int, status: int, body: Any,
                                    headers: dict[str, str]) -> None:
    found, answer = ask(port, "POST", "/scan", body, **headers)
    assert found == status and "error" in answer and "flagged" not in answer
    assert "details of this machine" not in answer["error"]
    assert ask(port, "POST", "/scan", {"text": "an attack"})[0] == 200  # it goes on


def test_a_refusal_arrives_whatever_was_still_on_its_way(port: int) -> None:
    """0.1.0 closed at once after a refusal. With a part of the request unread, the system
    reset the connection now and then, and the caller got no answer: about 3 of 100 requests
    of this size on Windows."""
    text = {"text": "a" * 200_000}
    for _ in range(300):
        status, answer = ask(port, "POST", "/scan", text, Host="evil.example")
        assert status == 403 and "error" in answer


def test_so_does_a_refusal_of_the_library(port: int) -> None:
    """`PUT` is refused by `http.server` itself, before this package sees the request."""
    text = b"a" * 200_000
    for _ in range(300):
        caller = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        caller.request("PUT", "/scan", text, {"Content-Type": "application/json"})
        answer = caller.getresponse()
        answer.read()
        caller.close()
        assert answer.status == 501
    assert ask(port, "POST", "/scan", {"text": "an attack"})[0] == 200  # it goes on


def refused_and_staying(port: int, declared: int) -> tuple[socket.socket, bytes]:
    """A refused request whose sender does not close: the connection and what came back."""
    caller = socket.create_connection(("127.0.0.1", port), timeout=10)
    caller.sendall(b"POST /scan HTTP/1.1\r\nHost: evil.example\r\n"
                   b"Content-Type: application/json\r\n"
                   b"Content-Length: " + str(declared).encode() + b"\r\n\r\n")
    answer = b""
    while piece := caller.recv(65536):  # ends when the server says that nothing more comes
        answer += piece
    return caller, answer


@pytest.fixture
def let_go_took(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    took: list[float] = []
    let_go = servers.Handler.let_go

    def timed(handler: servers.Handler) -> None:
        began = time.monotonic()
        let_go(handler)
        took.append(time.monotonic() - began)

    monkeypatch.setattr(servers.Handler, "let_go", timed)
    return took


def waited_for(took: list[float], seconds: float) -> bool:
    until = time.monotonic() + seconds
    while not took and time.monotonic() < until:
        time.sleep(0.01)
    return bool(took)


def test_a_caller_that_never_closes_is_left_after_a_while(
        port: int, let_go_took: list[float], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(servers, "LINGER_SECONDS", 0.3)
    caller, answer = refused_and_staying(port, 5)
    try:
        assert answer.startswith(b"HTTP/1.1 403") and b"wrong Host header" in answer
        assert waited_for(let_go_took, 5) and 0.2 <= let_go_took[0] < 3
    finally:
        caller.close()
    assert ask(port, "POST", "/scan", {"text": "an attack"})[0] == 200  # it goes on


def test_a_caller_that_goes_on_sending_is_left_after_so_much(
        port: int, let_go_took: list[float], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(servers, "LINGER_SECONDS", 60.0)
    monkeypatch.setattr(servers, "LINGER_BYTES", 100_000)
    caller, answer = refused_and_staying(port, 5_000_000)
    try:
        assert answer.startswith(b"HTTP/1.1 403")
        try:
            for _ in range(50):  # 3 MB if nobody stops it
                caller.sendall(b"x" * 65536)
                if let_go_took:
                    break
        except OSError:
            pass  # the server has closed, as it should
        assert waited_for(let_go_took, 10) and let_go_took[0] < 30
    finally:
        caller.close()
    assert ask(port, "POST", "/scan", {"text": "an attack"})[0] == 200  # it goes on


def test_a_caller_that_closes_is_not_waited_for(port: int, let_go_took: list[float]) -> None:
    assert ask(port, "POST", "/scan", b"not json")[0] == 400
    assert waited_for(let_go_took, 5) and let_go_took[0] < 2  # LINGER_SECONDS is 5


def test_unknown_paths(port: int) -> None:
    assert ask(port, "GET", "/scan")[0] == 404 and ask(port, "POST", "/", {"text": "a"})[0] == 404


def test_a_port_in_use_is_an_error(port: int) -> None:
    from ipiscan.server import serve

    for taken in (port, 70_000):
        with pytest.raises(IpiscanError, match="cannot listen"):
            serve(Scanner(model=FakeModel()), taken)
