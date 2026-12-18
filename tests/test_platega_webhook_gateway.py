from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import pytest

from scripts import platega_webhook_gateway as gateway


NATIVE_PAYLOAD = "platega:0123456789abcdef0123456789abcdef"
CABINET_PAYLOAD = "res-connect:12345678-1234-4123-8123-123456789abc"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("payload", "expected"),
    (
        (NATIVE_PAYLOAD, gateway.NATIVE_UPSTREAM),
        (CABINET_PAYLOAD, gateway.CABINET_UPSTREAM),
    ),
)
def test_reviewed_namespaces_route_to_exactly_one_upstream(
    payload: str, expected: gateway.Upstream
) -> None:
    parsed, upstream = gateway.parse_callback(
        json.dumps({"payload": payload, "status": "CONFIRMED"}).encode()
    )
    assert parsed["payload"] == payload
    assert upstream == expected


@pytest.mark.parametrize(
    "payload",
    (
        None,
        "",
        "platega:../../cabinet",
        "platega:0123456789ABCDEF0123456789ABCDEF",
        "res-connect:12345678-1234-5123-8123-123456789abc",
        "res-connect:12345678-1234-4123-7123-123456789abc",
        "unknown:123",
    ),
)
def test_unknown_or_malformed_namespace_fails_closed(payload: object) -> None:
    with pytest.raises(gateway.InvalidCallback):
        gateway.select_upstream(payload)


@pytest.mark.parametrize("raw", (b"", b"[]", b"not-json", b"{}"))
def test_invalid_callback_body_is_rejected(raw: bytes) -> None:
    with pytest.raises(gateway.InvalidCallback):
        gateway.parse_callback(raw)


def test_callback_body_limit_is_enforced_before_routing() -> None:
    with pytest.raises(gateway.InvalidCallback):
        gateway.parse_callback(b"x" * (gateway.MAX_BODY_BYTES + 1))


def test_forwarder_only_passes_required_provider_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    observed: dict[str, object] = {}

    class Response:
        status = 200

        @staticmethod
        def read(_limit: int) -> bytes:
            return b'{"status":"ok"}'

        @staticmethod
        def getheader(_name: str, default: str) -> str:
            return default

    class Connection:
        def __init__(self, host: str, port: int, timeout: int) -> None:
            observed.update(host=host, port=port, timeout=timeout)

        def request(self, method: str, path: str, *, body: bytes, headers: dict[str, str]) -> None:
            observed.update(method=method, path=path, body=body, headers=headers)

        @staticmethod
        def getresponse() -> Response:
            return Response()

        @staticmethod
        def close() -> None:
            return None

    monkeypatch.setattr(gateway.http.client, "HTTPConnection", Connection)
    raw = json.dumps({"payload": NATIVE_PAYLOAD}).encode()
    result = gateway.forward_callback(
        gateway.NATIVE_UPSTREAM,
        raw,
        {
            "X-MerchantId": "merchant",
            "X-Secret": "secret",
            "Authorization": "must-not-forward",
            "Cookie": "must-not-forward",
        },
    )

    assert result == (200, "application/json", b'{"status":"ok"}')
    assert observed["headers"] == {
        "Content-Type": "application/json",
        "X-MerchantId": "merchant",
        "X-Secret": "secret",
    }


def test_slow_request_body_times_out_and_releases_gateway_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gateway, "MAX_CONCURRENT_REQUESTS", 2)
    monkeypatch.setattr(gateway, "REQUEST_IO_TIMEOUT_SECONDS", 0.25)
    server = gateway.BoundedThreadingHTTPServer(
        ("127.0.0.1", 0),
        gateway.PlategaWebhookHandler,
    )
    handler_errors: list[tuple[object, object]] = []
    monkeypatch.setattr(
        server,
        "handle_error",
        lambda request, client_address: handler_errors.append((request, client_address)),
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    address = server.server_address
    slow_clients: list[socket.socket] = []

    def request_status(raw_request: bytes) -> bytes:
        with socket.create_connection(address, timeout=1) as client:
            client.settimeout(1)
            client.sendall(raw_request)
            client.shutdown(socket.SHUT_WR)
            return client.recv(4096).split(b"\r\n", 1)[0]

    try:
        slow_request = (
            b"POST /platega-webhook HTTP/1.1\r\n"
            b"Host: local\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 32\r\n\r\n"
            b"{"
        )
        for _ in range(2):
            client = socket.create_connection(address, timeout=1)
            client.settimeout(2)
            client.sendall(slow_request)
            slow_clients.append(client)

        health_request = (
            b"GET /health HTTP/1.1\r\n"
            b"Host: local\r\n"
            b"Connection: close\r\n\r\n"
        )

        capacity_deadline = time.monotonic() + 1
        capacity_exhausted = False
        while time.monotonic() < capacity_deadline:
            if not server._request_slots.acquire(blocking=False):
                capacity_exhausted = True
                break
            server._request_slots.release()
            time.sleep(0.01)
        assert capacity_exhausted is True

        timeout_statuses = [
            client.recv(4096).split(b"\r\n", 1)[0]
            for client in slow_clients
        ]
        assert timeout_statuses == [
            b"HTTP/1.1 408 Request Timeout",
            b"HTTP/1.1 408 Request Timeout",
        ]

        recovery_deadline = time.monotonic() + 1
        recovered_status = b""
        while time.monotonic() < recovery_deadline:
            recovered_status = request_status(health_request)
            if recovered_status == b"HTTP/1.1 200 OK":
                break
            time.sleep(0.01)
        assert recovered_status == b"HTTP/1.1 200 OK"
        assert handler_errors == []
    finally:
        for client in slow_clients:
            client.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_byte_drip_headers_cannot_hold_gateway_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gateway, "MAX_CONCURRENT_REQUESTS", 1)
    monkeypatch.setattr(gateway, "REQUEST_IO_TIMEOUT_SECONDS", 0.2)
    server = gateway.BoundedThreadingHTTPServer(
        ("127.0.0.1", 0),
        gateway.PlategaWebhookHandler,
    )
    handler_errors: list[tuple[object, object]] = []
    monkeypatch.setattr(
        server,
        "handle_error",
        lambda request, client_address: handler_errors.append((request, client_address)),
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = socket.create_connection(server.server_address, timeout=1)
    client.settimeout(1)
    stop_drip = threading.Event()
    client.sendall(
        b"GET /health HTTP/1.1\r\n"
        b"Host: local\r\n"
        b"X-Stall: "
    )

    def drip_header() -> None:
        while not stop_drip.wait(0.04):
            try:
                client.sendall(b"a")
            except OSError:
                return

    drip_thread = threading.Thread(target=drip_header, daemon=True)
    drip_thread.start()

    def health_status() -> bytes:
        try:
            with socket.create_connection(server.server_address, timeout=1) as health_client:
                health_client.settimeout(1)
                health_client.sendall(
                    b"GET /health HTTP/1.1\r\n"
                    b"Host: local\r\n"
                    b"Connection: close\r\n\r\n"
                )
                return health_client.recv(4096).split(b"\r\n", 1)[0]
        except OSError:
            return b""

    try:
        recovery_deadline = time.monotonic() + 1
        recovered_status = b""
        while time.monotonic() < recovery_deadline:
            recovered_status = health_status()
            if recovered_status == b"HTTP/1.1 200 OK":
                break
            time.sleep(0.02)
        assert recovered_status == b"HTTP/1.1 200 OK"
        assert handler_errors == []
    finally:
        stop_drip.set()
        drip_thread.join(timeout=1)
        client.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_completed_requests_close_connections_and_release_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gateway, "MAX_CONCURRENT_REQUESTS", 2)
    server = gateway.BoundedThreadingHTTPServer(
        ("127.0.0.1", 0),
        gateway.PlategaWebhookHandler,
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    request = b"GET /health HTTP/1.1\r\nHost: local\r\n\r\n"

    def complete_request() -> bytes:
        with socket.create_connection(server.server_address, timeout=1) as client:
            client.settimeout(1)
            client.sendall(request)
            response = b""
            while True:
                chunk = client.recv(4096)
                if not chunk:
                    return response
                response += chunk

    try:
        responses = [complete_request(), complete_request(), complete_request()]
        assert all(response.startswith(b"HTTP/1.1 200 OK\r\n") for response in responses)
        assert all(b"\r\nConnection: close\r\n" in response for response in responses)
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_peer_disconnects_do_not_reach_server_error_logging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = gateway.BoundedThreadingHTTPServer(
        ("127.0.0.1", 0),
        gateway.PlategaWebhookHandler,
    )
    handler_errors: list[tuple[object, object]] = []
    monkeypatch.setattr(
        server,
        "handle_error",
        lambda request, client_address: handler_errors.append((request, client_address)),
    )

    def reset_during_body(_self: object, _content_length: int) -> bytes:
        raise ConnectionResetError

    monkeypatch.setattr(
        gateway.PlategaWebhookHandler,
        "_read_request_body",
        reset_during_body,
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    try:
        for _ in range(4):
            with socket.create_connection(server.server_address, timeout=1) as client:
                client.sendall(
                    b"POST /platega-webhook HTTP/1.1\r\n"
                    b"Host: local\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: 32\r\n\r\n"
                )

        deadline = time.monotonic() + 1
        all_slots_released = False
        while time.monotonic() < deadline:
            acquired = 0
            while acquired < gateway.MAX_CONCURRENT_REQUESTS:
                if not server._request_slots.acquire(blocking=False):
                    break
                acquired += 1
            for _ in range(acquired):
                server._request_slots.release()
            if acquired == gateway.MAX_CONCURRENT_REQUESTS:
                all_slots_released = True
                break
            time.sleep(0.01)
        assert handler_errors == []
        assert all_slots_released is True
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_public_caddy_routes_callback_to_gateway_before_web_fallback() -> None:
    caddy = (PROJECT_ROOT / "infra" / "Caddyfile").read_text(encoding="utf-8")
    callback = caddy.index("@plategaWebhook path /platega-webhook")
    request_buffer = caddy.index("request_buffers 32768")
    gateway_route = caddy.index("reverse_proxy platega-webhook-gateway:8080")
    fallback = caddy.index("reverse_proxy web:3000")
    assert callback < gateway_route < request_buffer < fallback


def test_payment_backends_share_only_the_named_callback_edge() -> None:
    root_compose = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    canary_compose = (
        PROJECT_ROOT / "infra" / "bedolaga" / "docker-compose.canary.yml"
    ).read_text(encoding="utf-8")
    cabinet_compose = (
        PROJECT_ROOT / "infra" / "bedolaga" / "docker-compose.cabinet.yml"
    ).read_text(encoding="utf-8")

    assert "dockerfile: infra/bedolaga/Dockerfile.platega-webhook-gateway" in root_compose
    assert "name: res-connect-payment-edge" in root_compose
    assert "bedolaga-canary-payments" in canary_compose
    assert "bedolaga-cabinet-api" in cabinet_compose
    assert "ports:" not in canary_compose
