from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from bedolaga_canary_preflight import parse_env, parse_json_object, validate_canary


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Revalidate every Bedolaga canary process start"
    )
    parser.add_argument("--guard-file", type=Path, required=True)
    parser.add_argument("--evidence-file", type=Path, required=True)
    parser.add_argument("--source-lock", type=Path, required=True)
    parser.add_argument("--mode", choices=("production-canary",), required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    command = list(args.command)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        print("Bedolaga canary entrypoint refused to start: command is missing.")
        return 1

    try:
        evidence, evidence_bytes = parse_json_object(args.evidence_file)
        source_lock, source_lock_bytes = parse_json_object(args.source_lock)
        errors = validate_canary(
            dict(os.environ),
            parse_env(args.guard_file),
            evidence,
            evidence_bytes,
            source_lock,
            source_lock_bytes,
            datetime.now(UTC),
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        errors = ["canary guard, evidence, or source lock could not be read safely"]

    if errors:
        print("Bedolaga canary entrypoint refused to start:")
        for error in errors:
            print(f"- {error}")
        return 1

    print("Fresh canary guard, evidence, and source lock verified.")
    os.execvp(command[0], command)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
