from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import signal
import threading
from pathlib import Path
from typing import Any

try:
    from .bedolaga_cutover_preflight import parse_env
except ImportError:  # Standalone mounted script inside the container.
    from bedolaga_cutover_preflight import parse_env


TELEGRAM_HOST = "api.telegram.org"
ALLOWED_METHODS = frozenset({"getMe", "getWebhookInfo"})
BOT_TOKEN_PATTERN = re.compile(r"^[1-9][0-9]{4,}:[A-Za-z0-9_-]{20,}$")
READY_FILE = Path("/tmp/res-connect-bedolaga-cutover-ready")


def telegram_read(token: str, method: str) -> dict[str, Any]:
    """Call one explicitly allowlisted, non-mutating Telegram Bot API method."""

    if method not in ALLOWED_METHODS:
        raise ValueError("Telegram method is not allowed in cutover read-only mode")
    if BOT_TOKEN_PATTERN.fullmatch(token) is None:
        raise ValueError("Telegram token format is invalid")

    connection = http.client.HTTPSConnection(TELEGRAM_HOST, timeout=10)
    try:
        connection.request(
            "GET",
            f"/bot{token}/{method}",
            headers={"Accept": "application/json", "User-Agent": "RES-Connect-Cutover/1"},
        )
        response = connection.getresponse()
        payload_bytes = response.read(1024 * 1024)
    finally:
        connection.close()

    if response.status != 200:
        raise RuntimeError("Telegram identity probe returned a non-success status")
    payload = json.loads(payload_bytes.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise RuntimeError("Telegram identity probe returned an invalid response")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise RuntimeError("Telegram identity probe did not return an object")
    return result


def verify_identity(guard_file: Path) -> tuple[str, str | None]:
    if os.environ.get("CUTOVER_READ_ONLY", "").lower() != "true":
        raise RuntimeError("CUTOVER_READ_ONLY is not enabled")
    if os.environ.get("MAINTENANCE_MODE", "").lower() != "true":
        raise RuntimeError("MAINTENANCE_MODE is not enabled")

    guard = parse_env(guard_file)
    expected_bot_id = guard.get("CUTOVER_BOT_TELEGRAM_ID", "")
    token = os.environ.get("BOT_TOKEN", "")

    identity = telegram_read(token, "getMe")
    actual_bot_id = str(identity.get("id") or "")
    if actual_bot_id != expected_bot_id:
        raise RuntimeError("Telegram bot identity does not match the cutover guard")

    webhook = telegram_read(token, "getWebhookInfo")
    if webhook.get("url"):
        raise RuntimeError("Telegram webhook must be absent before maintenance cutover")

    username = identity.get("username")
    return actual_bot_id, username if isinstance(username, str) else None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Hold a verified Bedolaga image without consuming Telegram updates"
    )
    parser.add_argument("--guard-file", type=Path, required=True)
    args = parser.parse_args()

    try:
        bot_id, username = verify_identity(args.guard_file)
    except Exception:
        READY_FILE.unlink(missing_ok=True)
        print("Bedolaga cutover read-only probe failed; no consumer was started.")
        return 1

    READY_FILE.write_text("ready\n", encoding="ascii")
    public_name = f"@{username}" if username else "username unavailable"
    print(
        "Bedolaga image is held in strict read-only cutover mode: "
        f"bot {bot_id} ({public_name}), webhook absent, polling disabled."
    )

    stopped = threading.Event()

    def stop(_signum: int, _frame: object) -> None:
        stopped.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    stopped.wait()
    READY_FILE.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
