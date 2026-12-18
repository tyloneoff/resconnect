from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final, Mapping


LISTEN_HOST: Final = "0.0.0.0"
LISTEN_PORT: Final = 8080
CALLBACK_PATH: Final = "/platega-webhook"
MAX_BODY_BYTES: Final = 32 * 1024
MAX_RESPONSE_BYTES: Final = 64 * 1024
MAX_CONCURRENT_REQUESTS: Final = 32
REQUEST_IO_TIMEOUT_SECONDS: Final = 10.0

NATIVE_PAYLOAD: Final = re.compile(r"^platega:[0-9a-f]{32}$")
CABINET_PAYLOAD: Final = re.compile(
    r"^res-connect:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-"
    r"[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


@dataclass(frozen=True)
class Upstream:
    host: str
    port: int
    path: str = CALLBACK_PATH


NATIVE_UPSTREAM: Final = Upstream("bedolaga-canary-payments", 8080)
CABINET_UPSTREAM: Final = Upstream("bedolaga-cabinet-api", 8080)


class InvalidCallback(ValueError):
    pass


class UpstreamFailure(RuntimeError):
    pass


def select_upstream(payload: object) -> Upstream:
    """Route only the two reviewed, non-overlapping correlation namespaces."""

    if not isinstance(payload, str):
        raise InvalidCallback("callback payload is missing")
    if NATIVE_PAYLOAD.fullmatch(payload):
        return NATIVE_UPSTREAM
    if CABINET_PAYLOAD.fullmatch(payload):
        return CABINET_UPSTREAM
    raise InvalidCallback("callback payload namespace is not approved")


def parse_callback(raw_body: bytes) -> tuple[dict[str, object], Upstream]:
    if not raw_body or len(raw_body) > MAX_BODY_BYTES:
        raise InvalidCallback("callback body size is invalid")
    try:
        parsed = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidCallback("callback body is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise InvalidCallback("callback body must be an object")
    return parsed, select_upstream(parsed.get("payload"))


def forward_callback(
    upstream: Upstream,
    raw_body: bytes,
    incoming_headers: Mapping[str, str],
) -> tuple[int, str, bytes]:
    """Forward only provider authentication and the original bounded JSON body."""

    headers = {
        "Content-Type": "application/json",
        "X-MerchantId": incoming_headers.get("X-MerchantId", ""),
        "X-Secret": incoming_headers.get("X-Secret", ""),
    }
    connection = http.client.HTTPConnection(upstream.host, upstream.port, timeout=10)
    try:
        connection.request("POST", upstream.path, body=raw_body, headers=headers)
        response = connection.getresponse()
        response_body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(response_body) > MAX_RESPONSE_BYTES:
            raise UpstreamFailure("upstream response is too large")
        content_type = response.getheader("Content-Type", "application/json")
        if not content_type.lower().startswith("application/json"):
            content_type = "application/json"
        return response.status, content_type, response_body
    except (OSError, TimeoutError, http.client.HTTPException) as exc:
        raise UpstreamFailure("payment callback upstream is unavailable") from exc
    finally:
        connection.close()


class PlategaWebhookHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = ""
    sys_version = ""

    def _close_stalled_headers(self) -> None:
        self._header_deadline_expired = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _cancel_header_deadline(self) -> None:
        timer = getattr(self, "_header_deadline_timer", None)
        if timer is not None:
            timer.cancel()
            self._header_deadline_timer = None

    def handle_one_request(self) -> None:
        self._header_deadline_expired = False
        timer = threading.Timer(
            REQUEST_IO_TIMEOUT_SECONDS,
            self._close_stalled_headers,
        )
        timer.daemon = True
        self._header_deadline_timer = timer
        timer.start()
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Peers routinely disappear while a request or response is in
            # flight. Treat those disconnects as a closed request instead of
            # delegating them to BaseServer.handle_error, which would emit a
            # traceback for attacker-controlled traffic.
            self.close_connection = True
        except (OSError, ValueError):
            if not self._header_deadline_expired:
                raise
            self.close_connection = True
        finally:
            self._cancel_header_deadline()

    def parse_request(self) -> bool:
        try:
            return super().parse_request()
        finally:
            # `handle_one_request` reads the request line before this method;
            # cancelling here makes the deadline cover all headers but not the
            # bounded body read or upstream request.
            self._cancel_header_deadline()

    def _send(self, status: int, body: bytes, *, content_type: str = "application/json") -> None:
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _json_error(self, status: int, reason: str) -> None:
        body = json.dumps(
            {"status": "error", "reason": reason},
            separators=(",", ":"),
        ).encode("utf-8")
        self._send(status, body)

    def _read_request_body(self, content_length: int) -> bytes:
        deadline = time.monotonic() + REQUEST_IO_TIMEOUT_SECONDS
        remaining = content_length
        chunks: list[bytes] = []
        try:
            while remaining:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    raise TimeoutError
                self.connection.settimeout(timeout)
                chunk = self.rfile.read1(min(remaining, 8192))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
        finally:
            self.connection.settimeout(REQUEST_IO_TIMEOUT_SECONDS)
        return b"".join(chunks)

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path not in {"/health", CALLBACK_PATH}:
            self._json_error(404, "not_found")
            return
        self._send(200, b'{"status":"ok"}')

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        if self.path != CALLBACK_PATH:
            self._json_error(404, "not_found")
            return
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("application/json"):
            self._json_error(415, "unsupported_media_type")
            return
        raw_length = self.headers.get("Content-Length", "")
        try:
            content_length = int(raw_length)
        except ValueError:
            self._json_error(400, "invalid_content_length")
            return
        if content_length <= 0 or content_length > MAX_BODY_BYTES:
            self._json_error(413, "body_too_large")
            return
        try:
            raw_body = self._read_request_body(content_length)
        except TimeoutError:
            self.close_connection = True
            try:
                self._json_error(408, "request_timeout")
            except OSError:
                # The peer may disconnect after stalling. Keep timeout handling
                # local and never log callback bodies or authentication headers.
                pass
            return
        if len(raw_body) != content_length:
            self._json_error(400, "incomplete_body")
            return
        try:
            _, upstream = parse_callback(raw_body)
            status, response_type, response_body = forward_callback(
                upstream,
                raw_body,
                self.headers,
            )
        except InvalidCallback:
            self._json_error(400, "invalid_callback")
            return
        except UpstreamFailure:
            self._json_error(502, "upstream_unavailable")
            return
        self._send(status, response_body, content_type=response_type)

    def log_message(self, _format: str, *_args: object) -> None:
        # Callback bodies and authentication headers must never reach access logs.
        return


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Bound both worker threads and concurrent upstream connections."""

    daemon_threads = True
    request_queue_size = MAX_CONCURRENT_REQUESTS

    def __init__(self, *args: object, **kwargs: object) -> None:
        self._request_slots = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
        super().__init__(*args, **kwargs)

    def get_request(self):
        request, client_address = super().get_request()
        request.settimeout(REQUEST_IO_TIMEOUT_SECONDS)
        return request, client_address

    def process_request(self, request: object, client_address: object) -> None:
        if not self._request_slots.acquire(blocking=False):
            try:
                body = b'{"status":"error","reason":"server_busy"}'
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\n".encode()
                    + b"Cache-Control: no-store\r\n"
                    b"Connection: close\r\n\r\n"
                    + body
                )
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_slots.release()
            raise

    def process_request_thread(self, request: object, client_address: object) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


def main() -> int:
    server = BoundedThreadingHTTPServer(
        (LISTEN_HOST, LISTEN_PORT),
        PlategaWebhookHandler,
    )
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
