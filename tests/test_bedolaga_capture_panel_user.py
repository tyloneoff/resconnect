from __future__ import annotations

import hashlib
import importlib
import json
from datetime import UTC, datetime

import pytest


@pytest.fixture
def capture_module():
    return importlib.import_module("scripts.bedolaga_capture_panel_user")


class FakeResponse:
    status = 200

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self, _limit: int) -> bytes:
        return self._body

    def getheader(self, name: str, default: str = "") -> str:
        return {
            "Content-Type": "application/json; charset=utf-8",
            "Content-Encoding": "identity",
        }.get(name, default)


class FakeConnection:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.request_call = None
        self.closed = False

    def request(self, method, path, headers):
        self.request_call = (method, path, headers)

    def getresponse(self):
        return FakeResponse(self.body)

    def close(self):
        self.closed = True


def test_capture_writes_exact_body_and_canonical_freshness_sidecar(
    capture_module, monkeypatch, tmp_path
) -> None:
    body = b'{"response":{"uuid":"20000000-0000-4000-8000-000000000001"}}\n'
    connection = FakeConnection(body)
    monkeypatch.setattr(
        capture_module.http.client,
        "HTTPSConnection",
        lambda *_args, **_kwargs: connection,
    )
    body_path = tmp_path / "panel.json"
    evidence_path = tmp_path / "panel.evidence.json"

    panel_sha, evidence_sha = capture_module.capture(
        base_url="https://admin.vpn.example.com",
        token="protected-token",
        user_uuid="20000000-0000-4000-8000-000000000001",
        body_path=body_path,
        evidence_path=evidence_path,
        fetched_at=datetime(2026, 7, 22, 12, 0, tzinfo=UTC),
    )

    assert body_path.read_bytes() == body
    evidence_bytes = evidence_path.read_bytes()
    evidence = json.loads(evidence_bytes)
    assert evidence_bytes == capture_module._canonical_json_bytes(evidence)
    assert evidence["method"] == "GET"
    assert evidence["fetched_at"] == "2026-07-22T12:00:00.000000Z"
    assert evidence["panel_user_sha256"] == panel_sha == hashlib.sha256(body).hexdigest()
    assert evidence_sha == hashlib.sha256(evidence_bytes).hexdigest()
    assert connection.request_call[0:2] == (
        "GET",
        "/api/users/20000000-0000-4000-8000-000000000001",
    )
    assert connection.request_call[2]["Authorization"] == "Bearer protected-token"
    assert connection.closed is True


def test_capture_rejects_non_https_panel_origin(capture_module, tmp_path) -> None:
    with pytest.raises(capture_module.CaptureError):
        capture_module.capture(
            base_url="http://panel.example.test",
            token="protected-token",
            user_uuid="20000000-0000-4000-8000-000000000001",
            body_path=tmp_path / "panel.json",
            evidence_path=tmp_path / "panel.evidence.json",
        )

    assert list(tmp_path.iterdir()) == []


def test_capture_rejects_unapproved_https_origin_before_sending_token(
    capture_module, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(
        capture_module.http.client,
        "HTTPSConnection",
        lambda *_args, **_kwargs: pytest.fail("network must not be opened"),
    )

    with pytest.raises(capture_module.CaptureError):
        capture_module.capture(
            base_url="https://attacker.example",
            token="protected-token",
            user_uuid="20000000-0000-4000-8000-000000000001",
            body_path=tmp_path / "panel.json",
            evidence_path=tmp_path / "panel.evidence.json",
        )


def test_capture_never_overwrites_existing_artifact(
    capture_module, monkeypatch, tmp_path
) -> None:
    body = b'{"response":{}}\n'
    connection = FakeConnection(body)
    monkeypatch.setattr(
        capture_module.http.client,
        "HTTPSConnection",
        lambda *_args, **_kwargs: connection,
    )
    body_path = tmp_path / "panel.json"
    evidence_path = tmp_path / "panel.evidence.json"
    body_path.write_bytes(b"preserve")

    with pytest.raises(capture_module.CaptureError):
        capture_module.capture(
            base_url="https://admin.vpn.example.com",
            token="protected-token",
            user_uuid="20000000-0000-4000-8000-000000000001",
            body_path=body_path,
            evidence_path=evidence_path,
        )

    assert body_path.read_bytes() == b"preserve"
    assert evidence_path.exists() is False


def test_capture_does_not_follow_panel_redirects(
    capture_module, monkeypatch, tmp_path
) -> None:
    class RedirectResponse(FakeResponse):
        status = 302

    class RedirectConnection(FakeConnection):
        def getresponse(self):
            return RedirectResponse(b'{}')

    monkeypatch.setattr(
        capture_module.http.client,
        "HTTPSConnection",
        lambda *_args, **_kwargs: RedirectConnection(b'{}'),
    )

    with pytest.raises(capture_module.CaptureError):
        capture_module.capture(
            base_url="https://admin.vpn.example.com",
            token="protected-token",
            user_uuid="20000000-0000-4000-8000-000000000001",
            body_path=tmp_path / "panel.json",
            evidence_path=tmp_path / "panel.evidence.json",
        )

    assert list(tmp_path.iterdir()) == []
