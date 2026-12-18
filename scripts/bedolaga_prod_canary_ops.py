from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from typing import Any, Final


PINNED_COMMIT: Final = "ec0a2cdddb0801ca2e8f24179416cf67ad2f364a"
PINNED_IMAGE_VERSION: Final = "v3.65.1-res-connect-canary"
IMAGE_ID_PATTERN: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
ENV_NAME_PATTERN: Final = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
DOCKER_NAME_PATTERN: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class OpsError(RuntimeError):
    pass


def _protected_env(name: str) -> str:
    if ENV_NAME_PATTERN.fullmatch(name) is None:
        raise OpsError("invalid environment variable name")
    value = os.environ.get(name, "")
    if not value:
        raise OpsError("required guard value is absent")
    return value


def _docker_json(args: list[str]) -> Mapping[str, Any]:
    try:
        completed = subprocess.run(
            ["docker", *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OpsError("Docker inspection failed") from exc
    if completed.returncode != 0:
        raise OpsError("Docker inspection failed")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise OpsError("Docker returned invalid inspection data") from exc
    if (
        not isinstance(payload, list)
        or len(payload) != 1
        or not isinstance(payload[0], Mapping)
    ):
        raise OpsError("Docker returned unexpected inspection data")
    return payload[0]


def _labels(record: Mapping[str, Any]) -> Mapping[str, Any]:
    config = record.get("Config")
    if not isinstance(config, Mapping):
        return {}
    labels = config.get("Labels")
    return labels if isinstance(labels, Mapping) else {}


def verify_image(
    reference: str,
    expected_image_id: str,
    *,
    expected_revision: str = PINNED_COMMIT,
    expected_version: str = PINNED_IMAGE_VERSION,
) -> None:
    if DOCKER_NAME_PATTERN.fullmatch(reference) is None and ":" not in reference:
        raise OpsError("image reference is invalid")
    if IMAGE_ID_PATTERN.fullmatch(expected_image_id) is None:
        raise OpsError("expected image ID is invalid")
    record = _docker_json(["image", "inspect", reference])
    labels = _labels(record)
    if (
        record.get("Id") != expected_image_id
        or labels.get("org.opencontainers.image.revision") != expected_revision
        or labels.get("org.opencontainers.image.version") != expected_version
    ):
        raise OpsError("the local image does not match the approved build")


def verify_container(
    container: str,
    expected_image_id: str,
    *,
    expected_running: bool,
    expected_project: str,
    expected_service: str,
    expected_restart_policy: str,
) -> None:
    if DOCKER_NAME_PATTERN.fullmatch(container) is None:
        raise OpsError("container name is invalid")
    if IMAGE_ID_PATTERN.fullmatch(expected_image_id) is None:
        raise OpsError("expected image ID is invalid")
    record = _docker_json(["container", "inspect", container])
    labels = _labels(record)
    state = record.get("State")
    host_config = record.get("HostConfig")
    restart_policy = (
        host_config.get("RestartPolicy") if isinstance(host_config, Mapping) else None
    )
    running = state.get("Running") if isinstance(state, Mapping) else None
    status = state.get("Status") if isinstance(state, Mapping) else None
    policy_name = restart_policy.get("Name") if isinstance(restart_policy, Mapping) else None
    valid_status = status == "running" if expected_running else status in {"exited", "created"}
    if (
        record.get("Name") != f"/{container}"
        or record.get("Image") != expected_image_id
        or running is not expected_running
        or not valid_status
        or policy_name != expected_restart_policy
        or labels.get("com.docker.compose.project") != expected_project
        or labels.get("com.docker.compose.service") != expected_service
    ):
        raise OpsError("legacy container identity or state does not match the cutover guard")


def assert_volume_absent(name: str) -> None:
    if DOCKER_NAME_PATTERN.fullmatch(name) is None:
        raise OpsError("volume name is invalid")
    try:
        completed = subprocess.run(
            ["docker", "volume", "ls", "--format", "{{.Name}}"],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OpsError("Docker volume inspection failed") from exc
    if completed.returncode != 0:
        raise OpsError("Docker volume inspection failed")
    observed = {line.strip() for line in completed.stdout.splitlines() if line.strip()}
    if name in observed:
        raise OpsError("the protected production volume already exists")


def _bool(value: str) -> bool:
    if value == "true":
        return True
    if value == "false":
        return False
    raise argparse.ArgumentTypeError("expected true or false")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only production canary Docker identity and state guards"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    image = commands.add_parser("verify-image")
    image.add_argument("--reference", default="res-connect-bedolaga:v3.65.1")
    image.add_argument(
        "--expected-image-id-env", default="BEDOLAGA_EXPECTED_IMAGE_ID"
    )
    image.add_argument("--expected-revision", default=PINNED_COMMIT)
    image.add_argument("--expected-version", default=PINNED_IMAGE_VERSION)

    legacy = commands.add_parser("verify-legacy")
    legacy.add_argument("--container", default="res-connect-bot-1")
    legacy.add_argument(
        "--expected-image-id-env", default="LEGACY_BOT_EXPECTED_IMAGE_ID"
    )
    legacy.add_argument("--expected-running", type=_bool, required=True)
    legacy.add_argument("--expected-project", default="res-connect")
    legacy.add_argument("--expected-service", default="bot")
    legacy.add_argument("--expected-restart-policy", default="unless-stopped")

    volume = commands.add_parser("assert-volume-absent")
    volume.add_argument("--name", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "verify-image":
            verify_image(
                args.reference,
                _protected_env(args.expected_image_id_env),
                expected_revision=args.expected_revision,
                expected_version=args.expected_version,
            )
        elif args.command == "verify-legacy":
            verify_container(
                args.container,
                _protected_env(args.expected_image_id_env),
                expected_running=args.expected_running,
                expected_project=args.expected_project,
                expected_service=args.expected_service,
                expected_restart_policy=args.expected_restart_policy,
            )
        else:
            assert_volume_absent(args.name)
    except Exception:
        print("Production canary operations guard failed closed.")
        return 1
    print(f"Production canary operations guard passed: {args.command}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
