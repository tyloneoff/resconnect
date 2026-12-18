from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import ssl
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Sequence
from urllib.parse import quote, urlparse
from uuid import UUID


MAX_PANEL_BYTES: Final = 1024 * 1024
ENV_NAME_PATTERN: Final = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
EVIDENCE_KIND: Final = "res-connect-remnawave-panel-get"
APPROVED_PANEL_ORIGIN: Final = "https://admin.vpn.example.com"


class CaptureError(RuntimeError):
    pass


def _canonical_json_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _env(name: str) -> str:
    if ENV_NAME_PATTERN.fullmatch(name) is None:
        raise CaptureError("invalid environment variable name")
    value = os.environ.get(name, "")
    if not value or "\r" in value or "\n" in value:
        raise CaptureError("required protected environment value is absent")
    return value


def _canonical_uuid(value: str) -> str:
    try:
        parsed = UUID(value)
    except (ValueError, TypeError, AttributeError) as exc:
        raise CaptureError("panel user UUID is invalid") from exc
    if str(parsed) != value:
        raise CaptureError("panel user UUID is not canonical")
    return value


def _request_target(base_url: str, user_uuid: str) -> tuple[str, int | None, str]:
    parsed = urlparse(base_url)
    if (
        base_url.rstrip("/") != APPROVED_PANEL_ORIGIN
        or parsed.scheme != "https"
        or parsed.hostname != "admin.vpn.example.com"
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.params
        or parsed.path not in ("", "/")
    ):
        raise CaptureError("panel base URL is not the approved HTTPS origin")
    request_path = f"/api/users/{quote(user_uuid, safe='')}"
    return parsed.hostname, parsed.port, request_path


def fetch_panel_user(base_url: str, token: str, user_uuid: str) -> bytes:
    host, port, request_path = _request_target(base_url, _canonical_uuid(user_uuid))
    connection = http.client.HTTPSConnection(
        host,
        port=port,
        timeout=15,
        context=ssl.create_default_context(),
    )
    try:
        connection.request(
            "GET",
            request_path,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "Authorization": f"Bearer {token}",
                "User-Agent": "res-connect-bedolaga-cutover/1",
            },
        )
        response = connection.getresponse()
        body = response.read(MAX_PANEL_BYTES + 1)
        content_type = response.getheader("Content-Type", "").lower()
        content_encoding = response.getheader("Content-Encoding", "").lower()
    finally:
        connection.close()

    if response.status != 200:
        raise CaptureError("panel GET was rejected")
    if len(body) == 0 or len(body) > MAX_PANEL_BYTES:
        raise CaptureError("panel GET body has an invalid size")
    if "application/json" not in content_type:
        raise CaptureError("panel GET did not return JSON")
    if content_encoding not in ("", "identity"):
        raise CaptureError("panel GET returned an unsupported content encoding")
    try:
        parsed_body = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CaptureError("panel GET body is not valid UTF-8 JSON") from exc
    if not isinstance(parsed_body, dict):
        raise CaptureError("panel GET body must contain one JSON object")
    return body


def write_private_new_file(path: Path, data: bytes) -> None:
    if not path.parent.is_dir():
        raise CaptureError("capture directory does not exist")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as exc:
        raise CaptureError("capture artifact could not be created safely") from exc
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        path.chmod(0o600)
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def capture(
    *,
    base_url: str,
    token: str,
    user_uuid: str,
    body_path: Path,
    evidence_path: Path,
    fetched_at: datetime | None = None,
) -> tuple[str, str]:
    if body_path.resolve() == evidence_path.resolve():
        raise CaptureError("body and evidence paths must differ")
    body = fetch_panel_user(base_url, token, user_uuid)
    panel_sha256 = hashlib.sha256(body).hexdigest()
    timestamp = (fetched_at or datetime.now(UTC)).astimezone(UTC)
    evidence = {
        "schema_version": 1,
        "kind": EVIDENCE_KIND,
        "method": "GET",
        "fetched_at": timestamp.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
        "panel_user_sha256": panel_sha256,
        "response_size_bytes": len(body),
    }
    evidence_bytes = _canonical_json_bytes(evidence)
    write_private_new_file(body_path, body)
    try:
        write_private_new_file(evidence_path, evidence_bytes)
    except Exception:
        try:
            body_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return panel_sha256, hashlib.sha256(evidence_bytes).hexdigest()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Capture one fresh GET-only Remnawave user artifact"
    )
    parser.add_argument("--base-url-env", default="REMNAWAVE_BASE_URL")
    parser.add_argument("--token-env", default="REMNAWAVE_API_TOKEN")
    parser.add_argument("--user-uuid-env", default="REMNAWAVE_USER_UUID")
    parser.add_argument("--body", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        panel_sha256, evidence_sha256 = capture(
            base_url=_env(args.base_url_env),
            token=_env(args.token_env),
            user_uuid=_env(args.user_uuid_env),
            body_path=args.body,
            evidence_path=args.evidence,
        )
    except Exception:
        print("Panel GET capture failed safely.")
        return 1
    print(
        "Panel GET capture passed: "
        f"panel_sha256={panel_sha256} evidence_sha256={evidence_sha256}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
