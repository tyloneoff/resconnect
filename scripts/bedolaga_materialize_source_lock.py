from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Sequence

try:
    from scripts.bedolaga_verify_source_lock import verify_source_lock
except ModuleNotFoundError:
    from bedolaga_verify_source_lock import verify_source_lock


COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
TAG_PATTERN = re.compile(r"^v[0-9]+(?:\.[0-9]+){2}$")
REPOSITORY_PATTERN = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git$"
)


def _required_string(source: dict[str, Any], key: str) -> str:
    value = source.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"source lock {key} must be a non-empty string")
    return value


def materialize_source_lock(lock_path: Path) -> None:
    parsed: Any = json.loads(lock_path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict) or parsed.get("schema_version") != 1:
        raise ValueError("source lock schema is invalid")
    sources = parsed.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("source lock must contain sources")

    base = lock_path.parent.resolve()
    for raw_source in sources:
        if not isinstance(raw_source, dict):
            raise ValueError("source lock entries must be objects")
        directory = _required_string(raw_source, "directory")
        repository = _required_string(raw_source, "repository")
        tag = _required_string(raw_source, "tag")
        commit = _required_string(raw_source, "commit")
        if REPOSITORY_PATTERN.fullmatch(repository) is None:
            raise ValueError("source lock repository is not an approved GitHub HTTPS URL")
        if TAG_PATTERN.fullmatch(tag) is None:
            raise ValueError("source lock tag is not canonical")
        if COMMIT_PATTERN.fullmatch(commit) is None:
            raise ValueError("source lock commit is not canonical")

        relative = Path(directory)
        target = (base / relative).resolve()
        if relative.is_absolute() or relative.drive or not target.is_relative_to(base):
            raise ValueError("source lock directory escapes its root")
        if target.exists():
            # Never rewrite or clean an existing checkout. The verifier below
            # either accepts its exact bytes or fails closed for operator review.
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "git",
                "clone",
                "--no-checkout",
                "--filter=blob:none",
                "--depth=1",
                "--branch",
                tag,
                "--single-branch",
                repository,
                str(target),
            ],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(target), "checkout", "--detach", commit],
            check=True,
        )

    errors = verify_source_lock(lock_path)
    if errors:
        raise ValueError("; ".join(errors))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Materialize missing pinned vendor checkouts, then verify them."
    )
    parser.add_argument("source_lock", type=Path)
    args = parser.parse_args(argv)
    try:
        materialize_source_lock(args.source_lock)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        print(f"ERROR: locked sources were not materialized: {type(exc).__name__}")
        return 1
    print("Locked vendor sources are present and verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
