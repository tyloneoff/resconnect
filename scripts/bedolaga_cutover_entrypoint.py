from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from bedolaga_cutover_preflight import parse_env, validate_cutover


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Revalidate cutover evidence before every Bedolaga process start"
    )
    parser.add_argument("--guard-file", type=Path, required=True)
    parser.add_argument("--evidence-file", type=Path, required=True)
    parser.add_argument("--mode", choices=("maintenance-cutover",), required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()

    command = list(args.command)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        print("Bedolaga cutover entrypoint failed: a launch command is required")
        return 1

    try:
        evidence_bytes = args.evidence_file.read_bytes()
        evidence = json.loads(evidence_bytes.decode("utf-8"))
        if not isinstance(evidence, dict):
            raise ValueError("invalid evidence root")
        errors = validate_cutover(
            dict(os.environ),
            parse_env(args.guard_file),
            evidence,
            evidence_bytes,
            datetime.now(UTC),
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        errors = ["cutover guard or evidence could not be read safely"]

    if errors:
        print("Bedolaga cutover entrypoint refused to start:")
        for error in errors:
            print(f"- {error}")
        return 1

    print("Fresh cutover evidence verified; starting Bedolaga in read-only mode.")
    os.execvp(command[0], command)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
