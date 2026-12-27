"""A small HTTP server for programs that are not written in Python, on 127.0.0.1 only.

    POST /scan     {"text": "...", "threshold": 0.5}   -> score, flagged, label, chunks
    GET  /health                                       -> {"status": "ready", ...}

`threshold` may be left out. The answer to a scan that failed has a status of 400 or above and
an `error`, and never a `flagged`.

It binds to 127.0.0.1 and offers no way to bind to anything else. Other programs on this
machine can use it; web pages cannot: requests with another `Host` (DNS rebinding), with a
foreign `Origin`, or with a body that is not declared as JSON are refused. Texts are neither
logged nor stored. One text is scanned at a time, the others wait.

A refusal is often sent before the request has been read to its end. After every error the
server therefore says that it sends nothing more and reads what the caller is still sending, for
`LINGER_SECONDS` and `LINGER_BYTES` at most, before it closes. Closing at once made the system
reset the connection now and then, and the caller lost the answer with the reason (0.1.0).
"""

from __future__ import annotations

import json
import socket
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from ipiscan import __version__
from ipiscan.errors import InputError, IpiscanError, ScanTimeout
from ipiscan.scanner import Scanner

ADDRESS = "127.0.0.1"
MAX_BODY_BYTES = 10_000_000
# After an error: how long and how much of what the caller still sends is read and thrown away.
LINGER_SECONDS = 5.0
LINGER_BYTES = 4 * MAX_BODY_BYTES
FIELDS = {"text", "threshold"}


class Refused(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


class ScanServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this would let a second program bind to the same port.
    allow_reuse_address = False

    def __init__(self, scanner: Scanner, port: int) -> None:
        self.scanner = scanner
        self.one_at_a_time = threading.Lock()
        super().__init__((ADDRESS, port), Handler)

    @property
    def own_names(self) -> set[str]:
        return {f"{name}:{self.server_port}" for name in (ADDRESS, "localhost")}


class Handler(BaseHTTPRequestHandler):
    server: ScanServer
    protocol_version = "HTTP/1.1"
    server_version = "ipiscan"
    sys_version = ""
    timeout = 30  # seconds to wait for a client that stops sending

    def log_message(self, format: str, *args: Any) -> None:
        """Nothing is logged."""

    def answer(self, status: HTTPStatus, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if status >= HTTPStatus.BAD_REQUEST:  # what is left of the request may not be read
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)
        if status >= HTTPStatus.BAD_REQUEST:
            self.let_go()

    def send_error(self, code: int, message: str | None = None,
                   explain: str | None = None) -> None:
        """What `http.server` refuses by itself: another method, a request line it cannot read."""
        super().send_error(code, message, explain)
        self.let_go()

    def let_go(self) -> None:
        """After an error, before the connection is closed: tell the caller that nothing more
        comes, and read what it still sends until it closes, the time is up or it was too much.
        Closing while a part of the request is unread resets the connection, and the answer that
        was just sent can be lost on the way. The limits keep a caller that goes on sending, or
        never closes, from holding this thread."""
        deadline = time.monotonic() + LINGER_SECONDS
        left = LINGER_BYTES
        try:
            self.connection.shutdown(socket.SHUT_WR)
            while left > 0:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    break
                self.connection.settimeout(wait)
                data = self.connection.recv(min(65536, left))
                if not data:
                    break
                left -= len(data)
        except OSError:  # a timeout, a reset, a caller that has gone: there is nobody to tell
            pass

    def check_caller(self) -> None:
        if self.headers.get("Host", "").lower() not in self.server.own_names:
            raise Refused(HTTPStatus.FORBIDDEN, "wrong Host header")
        origin = self.headers.get("Origin")
        if origin is not None and origin.lower() not in {
                f"http://{name}" for name in self.server.own_names}:
            raise Refused(HTTPStatus.FORBIDDEN, "requests from web pages are refused")

    def body(self) -> dict[str, Any]:
        if self.headers.get_content_type() != "application/json":
            raise Refused(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send application/json")
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit():
            raise Refused(HTTPStatus.LENGTH_REQUIRED, "send a Content-Length")
        if int(length) > MAX_BODY_BYTES:
            raise Refused(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                          f"more than {MAX_BODY_BYTES} bytes; nothing was scanned")
        data = self.rfile.read(int(length))
        if len(data) != int(length):
            raise Refused(HTTPStatus.BAD_REQUEST, "the body ended early")
        try:
            found = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError) as error:
            raise Refused(HTTPStatus.BAD_REQUEST, f"not JSON in UTF-8: {error}") from error
        if not isinstance(found, dict) or "text" not in found or found.keys() - FIELDS:
            raise Refused(HTTPStatus.BAD_REQUEST, 'send {"text": ...}, and "threshold" or not')
        return found

    def respond(self, work: Any) -> None:
        """Whatever goes wrong becomes an error, never a result."""
        try:
            self.check_caller()
            status, answer = HTTPStatus.OK, work()
        except Refused as error:
            status, answer = error.status, {"error": str(error)}
        except InputError as error:
            status, answer = HTTPStatus.BAD_REQUEST, {"error": str(error)}
        except ScanTimeout as error:
            status, answer = HTTPStatus.GATEWAY_TIMEOUT, {"error": str(error)}
        except IpiscanError as error:
            status, answer = HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(error)}
        except (ConnectionError, TimeoutError):
            self.close_connection = True
            return
        except Exception as error:
            status = HTTPStatus.INTERNAL_SERVER_ERROR
            answer = {"error": f"unexpected {type(error).__name__}"}
        self.answer(status, answer)

    def scan(self) -> dict[str, Any]:
        if self.path != "/scan":
            raise Refused(HTTPStatus.NOT_FOUND, "there is POST /scan and GET /health")
        body = self.body()
        with self.server.one_at_a_time:
            return self.server.scanner.scan(
                body["text"], threshold=body.get("threshold")).to_dict()

    def health(self) -> dict[str, Any]:
        if self.path != "/health":
            raise Refused(HTTPStatus.NOT_FOUND, "there is POST /scan and GET /health")
        return {"status": "ready", "version": __version__,
                "threshold": self.server.scanner.threshold}

    def do_POST(self) -> None:
        self.respond(self.scan)

    def do_GET(self) -> None:
        self.respond(self.health)


def serve(scanner: Scanner, port: int) -> int:
    try:
        server = ScanServer(scanner, port)
    except (OSError, OverflowError) as error:
        raise InputError(f"cannot listen on {ADDRESS}:{port}: {error}") from error
    with server:
        print(f"ipiscan listens on http://{ADDRESS}:{server.server_port} (Ctrl+C stops it)",
              flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("stopped")
    return 0
