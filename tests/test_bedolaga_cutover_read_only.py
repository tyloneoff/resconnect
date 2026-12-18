from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts import bedolaga_cutover_read_only as launcher


class FakeResponse:
    def __init__(self, result: dict[str, object], status: int = 200) -> None:
        self.status = status
        self._payload = json.dumps({"ok": status == 200, "result": result}).encode()

    def read(self, _limit: int) -> bytes:
        return self._payload


def test_launcher_allows_only_identity_and_webhook_reads(monkeypatch) -> None:
    connection = MagicMock()
    connection.getresponse.return_value = FakeResponse({"id": 987654321})
    monkeypatch.setattr(launcher.http.client, "HTTPSConnection", lambda *_args, **_kwargs: connection)

    launcher.telegram_read(
        "987654321:production_token_for_controlled_cutover_abcdefghijk",
        "getMe",
    )

    connection.request.assert_called_once()
    assert connection.request.call_args.args[0] == "GET"


@pytest.mark.parametrize(
    "method",
    ("getUpdates", "setWebhook", "deleteWebhook", "sendMessage", "getFile"),
)
def test_launcher_rejects_every_non_allowlisted_method_before_http(
    monkeypatch, method: str
) -> None:
    connection_factory = MagicMock()
    monkeypatch.setattr(launcher.http.client, "HTTPSConnection", connection_factory)

    with pytest.raises(ValueError, match="not allowed"):
        launcher.telegram_read(
            "987654321:production_token_for_controlled_cutover_abcdefghijk",
            method,
        )

    connection_factory.assert_not_called()


def test_identity_probe_rejects_a_webhook_without_deleting_it(
    monkeypatch, tmp_path: Path
) -> None:
    guard = tmp_path / "guard.env"
    guard.write_text("CUTOVER_BOT_TELEGRAM_ID=987654321\n", encoding="utf-8")
    monkeypatch.setenv(
        "BOT_TOKEN",
        "987654321:production_token_for_controlled_cutover_abcdefghijk",
    )
    monkeypatch.setenv("CUTOVER_READ_ONLY", "true")
    monkeypatch.setenv("MAINTENANCE_MODE", "true")

    def fake_read(_token: str, method: str) -> dict[str, object]:
        if method == "getMe":
            return {"id": 987654321, "username": "example_vpn_bot"}
        assert method == "getWebhookInfo"
        return {"url": "https://unexpected.example/webhook"}

    monkeypatch.setattr(launcher, "telegram_read", fake_read)

    with pytest.raises(RuntimeError, match="webhook must be absent"):
        launcher.verify_identity(guard)
