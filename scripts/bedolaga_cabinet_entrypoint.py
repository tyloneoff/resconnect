from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Mapping, Sequence


def validate_process_environment(
    env_file: Path,
    process_environment: Mapping[str, str],
) -> None:
    try:
        from scripts.bedolaga_cabinet_preflight import parse_env
        from scripts.bedolaga_cabinet_runtime import RuntimeSettings
    except ModuleNotFoundError:
        from bedolaga_cabinet_preflight import parse_env
        from bedolaga_cabinet_runtime import RuntimeSettings

    file_values = parse_env(env_file)
    mismatched = [
        key
        for key, expected in file_values.items()
        if process_environment.get(key) != expected
    ]
    if mismatched:
        raise ValueError("process environment differs from the gated env file")
    RuntimeSettings.from_mapping(process_environment)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail-closed launcher for the narrow RES Connect checkout API."
    )
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--evidence-file", type=Path, required=True)
    parser.add_argument("--source-lock", type=Path, required=True)
    parser.add_argument("--verified-runtime-dir", type=Path, required=True)
    parser.add_argument(
        "--runtime-policy",
        type=Path,
        action="append",
        required=True,
    )
    args = parser.parse_args(argv)

    try:
        from scripts.bedolaga_cabinet_preflight import main as preflight_main
    except ModuleNotFoundError:
        from bedolaga_cabinet_preflight import main as preflight_main

    gate_arguments = [
        "--env-file",
        str(args.env_file),
        "--evidence-file",
        str(args.evidence_file),
        "--source-lock",
        str(args.source_lock),
        "--verified-runtime-dir",
        str(args.verified_runtime_dir),
        "--verify-sealed-runtime",
    ]
    for policy_path in args.runtime_policy:
        gate_arguments.extend(["--runtime-policy", str(policy_path)])
    gate_result = preflight_main(gate_arguments)
    if gate_result != 0:
        return gate_result

    # Re-validate the process environment independently.  The gate reads the
    # mounted env file, while uvicorn consumes the actual process environment;
    # checking both prevents a Compose/environment override from bypassing the
    # reviewed values.
    try:
        validate_process_environment(args.env_file, os.environ)
    except Exception as exc:
        print(f"ERROR: checkout runtime environment rejected: {type(exc).__name__}")
        return 78

    os.execvp(
        "uvicorn",
        [
            "uvicorn",
            "bedolaga_cabinet_runtime:create_app_from_env",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
            "--no-access-log",
            "--log-level",
            "warning",
        ],
    )
    return 70


if __name__ == "__main__":
    raise SystemExit(main())
