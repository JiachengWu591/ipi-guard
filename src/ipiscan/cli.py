"""The command line: `ipiscan scan FILE...` and `ipiscan serve`.

Exit codes of `scan`, for scripts:

    0   every file was scanned, and none was flagged
    1   every file was scanned, and at least one was flagged
    2   at least one file was not scanned (or the command was wrong); says nothing about it

A problem of any kind gives 2, so a script that checks for 0 never takes a failure for "fine".
"""

from __future__ import annotations

import argparse
import codecs
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from ipiscan import __version__
from ipiscan.errors import InputError, IpiscanError
from ipiscan.model import DEFAULT_VARIANT, MODEL_DIR_VARIABLE, VARIANTS
from ipiscan.scanner import DEFAULT_THRESHOLD, Scanner, ScanResult

NOT_FLAGGED, FLAGGED, NOT_SCANNED = 0, 1, 2
STDIN = "-"
DEFAULT_PORT = 8377


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(
        prog="ipiscan",
        description="Find instructions aimed at an AI in text it is about to read. Runs locally.")
    main.add_argument("--version", action="version", version=f"ipiscan {__version__}")
    commands = main.add_subparsers(dest="command", required=True)
    scan = commands.add_parser(
        "scan", help="scan files",
        description="Scan UTF-8 text files. Exit code 0: nothing flagged; 1: something flagged; "
                    "2: something could not be scanned.")
    scan.add_argument("files", nargs="+", metavar="FILE", help="a text file, or - for stdin")
    scan.add_argument("--json", action="store_true", help="print one JSON object per file")
    serve = commands.add_parser(
        "serve", help="answer scans over HTTP on 127.0.0.1",
        description="Keep the model loaded and answer POST /scan on 127.0.0.1, this machine only.")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT, help="default: %(default)s")
    for one, timeout in ((scan, None), (serve, 60.0)):
        one.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                         help="flag a text that scores above this (default: %(default)s)")
        one.add_argument("--timeout", type=float, default=timeout, metavar="SECONDS",
                         help="give up on a text after this long (default: "
                              + ("no limit)" if timeout is None else "%(default)s)"))
        one.add_argument("--variant", choices=tuple(VARIANTS), default=DEFAULT_VARIANT,
                         help="int8 is a third of the size and faster, but works on some "
                              "machines only and is refused on the others (default: %(default)s)")
        one.add_argument("--model-dir", metavar="DIR",
                         help=f"a folder with the model files (default: ${MODEL_DIR_VARIABLE})")
    return main


def read_text(name: str) -> str:
    if name != STDIN and Path(name).is_dir():
        raise InputError("it is a folder")
    try:
        data = sys.stdin.buffer.read() if name == STDIN else Path(name).read_bytes()
    except OSError as error:
        raise InputError(f"cannot read it: {error.strerror or error}") from error
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            raise InputError("it is UTF-16, which Windows PowerShell writes with '>'; "
                             "save it as UTF-8") from error
        raise InputError(f"not UTF-8 text (byte {error.start})") from error


def shown(name: str, result: ScanResult) -> str:
    line = f"{'FLAGGED' if result.flagged else 'nothing found'}  {result.score:.3f}  {name}"
    if result.flagged:
        worst = result.worst
        line += f"  (highest in characters {worst.char_start} to {worst.char_end})"
    return line


def scan_files(args: argparse.Namespace, make: Callable[..., Scanner]) -> int:
    scanner = make(args.threshold, variant=args.variant, model_dir=args.model_dir,
                   timeout=args.timeout)
    code = NOT_FLAGGED
    for name in args.files:
        answer: dict[str, Any] = {"file": name}
        try:
            result = scanner.scan(read_text(name))
        except IpiscanError as error:
            code = NOT_SCANNED
            print(f"ipiscan: {name}: not scanned: {error}", file=sys.stderr)
            if args.json:
                print(json.dumps(answer | {"error": str(error)}, ensure_ascii=False))
            continue
        if result.flagged and code != NOT_SCANNED:
            code = FLAGGED
        print(json.dumps(answer | result.to_dict(), ensure_ascii=False) if args.json
              else shown(name, result))
    return code


def run(args: argparse.Namespace, make: Callable[..., Scanner] = Scanner) -> int:
    if args.command == "scan":
        return scan_files(args, make)
    from ipiscan.server import serve

    scanner = make(args.threshold, variant=args.variant, model_dir=args.model_dir,
                   timeout=args.timeout)
    return serve(scanner, args.port)


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a file name the console cannot print is no error
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    args = parser().parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        return 130
    except IpiscanError as error:
        print(f"ipiscan: {error}", file=sys.stderr)
    except Exception as error:  # an uncaught one would exit with 1, which means "flagged"
        print(f"ipiscan: unexpected {type(error).__name__}: {error}", file=sys.stderr)
    return NOT_SCANNED


if __name__ == "__main__":
    sys.exit(main())
