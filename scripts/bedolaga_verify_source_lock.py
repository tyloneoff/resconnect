from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit


LOCK_SCHEMA_VERSION = 1
LOCK_KEYS = {"schema_version", "sources"}
SOURCE_KEYS = {
    "name",
    "directory",
    "repository",
    "tag",
    "commit",
    "license",
}
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
TAG_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


class GitCommandError(RuntimeError):
    pass


def _normalized_repository_url(raw_url: str) -> str:
    """Return a strict HTTPS repository identity with cosmetic suffixes removed."""

    if not isinstance(raw_url, str) or not raw_url or raw_url != raw_url.strip():
        raise ValueError("repository URL must be a non-empty trimmed string")

    parsed = urlsplit(raw_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("repository URL must be a credential-free HTTPS URL")

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("repository URL contains an invalid port") from exc

    path = parsed.path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    if (
        not path.startswith("/")
        or path in ("", "/")
        or "//" in path
        or "%" in path
        or any(part in (".", "..") for part in path.split("/"))
    ):
        raise ValueError("repository URL contains an invalid path")

    authority = parsed.hostname.lower()
    if port is not None:
        authority = f"{authority}:{port}"
    return f"https://{authority}{path}"


def _run_git(repo: Path, *arguments: str) -> str:
    environment = os.environ.copy()
    environment.update(
        {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    command = [
        "git",
        "-c",
        f"safe.directory={repo}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.autocrlf=false",
        "-c",
        "submodule.recurse=false",
        *arguments,
    ]
    try:
        result = subprocess.run(
            command,
            cwd=repo,
            env=environment,
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitCommandError("git command could not be executed") from exc
    if result.returncode != 0:
        raise GitCommandError("git command failed")
    return result.stdout.strip()


def _source_path(lock_directory: Path, directory: str) -> Path:
    relative = Path(directory)
    if (
        not directory
        or directory != directory.strip()
        or relative.is_absolute()
        or relative.drive
    ):
        raise ValueError("source directory must be a non-empty relative path")

    base = lock_directory.resolve()
    resolved = (base / relative).resolve()
    if not resolved.is_relative_to(base):
        raise ValueError("source directory resolves outside the lock directory")
    return resolved


def _validate_source_shape(
    source: object,
    index: int,
    lock_directory: Path,
) -> tuple[dict[str, str] | None, Path | None, list[str]]:
    label = f"source[{index}]"
    errors: list[str] = []
    if not isinstance(source, dict):
        return None, None, [f"{label} must be an object"]

    keys = set(source)
    if keys != SOURCE_KEYS:
        missing = sorted(SOURCE_KEYS - keys)
        unknown = sorted(keys - SOURCE_KEYS)
        if missing:
            errors.append(f"{label} is missing fields: {', '.join(missing)}")
        if unknown:
            errors.append(f"{label} contains unknown fields: {', '.join(unknown)}")

    values: dict[str, str] = {}
    for key in SOURCE_KEYS:
        value = source.get(key)
        if not isinstance(value, str) or not value:
            errors.append(f"{label}.{key} must be a non-empty string")
        else:
            values[key] = value

    name = values.get("name", "")
    if name and NAME_PATTERN.fullmatch(name) is None:
        errors.append(f"{label}.name contains unsupported characters")

    commit = values.get("commit", "")
    if commit and COMMIT_PATTERN.fullmatch(commit) is None:
        errors.append(f"{label}.commit must be a full lowercase 40-character SHA-1")

    tag = values.get("tag", "")
    if tag and (
        TAG_PATTERN.fullmatch(tag) is None
        or ".." in tag
        or "//" in tag
        or tag.endswith(("/", ".", ".lock"))
    ):
        errors.append(f"{label}.tag is not a safe Git tag name")

    repository = values.get("repository", "")
    if repository:
        try:
            _normalized_repository_url(repository)
        except ValueError as exc:
            errors.append(f"{label}.repository is invalid: {exc}")

    source_path: Path | None = None
    directory = values.get("directory", "")
    if directory:
        try:
            source_path = _source_path(lock_directory, directory)
        except ValueError as exc:
            errors.append(f"{label}.directory is invalid: {exc}")

    if errors:
        return None, source_path, errors
    return values, source_path, []


def _verify_checkout(source: dict[str, str], repo: Path) -> list[str]:
    name = source["name"]
    errors: list[str] = []
    if not repo.is_dir():
        return [f"{name}: source directory does not exist"]

    try:
        top_level = Path(_run_git(repo, "rev-parse", "--show-toplevel")).resolve()
    except (GitCommandError, OSError):
        return [f"{name}: source directory is not a readable Git worktree"]
    if os.path.normcase(str(top_level)) != os.path.normcase(str(repo.resolve())):
        errors.append(f"{name}: source directory is not the Git worktree root")

    try:
        origin_urls = _run_git(repo, "remote", "get-url", "--all", "origin").splitlines()
    except GitCommandError:
        origin_urls = []
    if len(origin_urls) != 1:
        errors.append(f"{name}: origin must contain exactly one fetch URL")
    else:
        try:
            expected_origin = _normalized_repository_url(source["repository"])
            actual_origin = _normalized_repository_url(origin_urls[0])
        except ValueError:
            errors.append(f"{name}: origin is not a valid normalized HTTPS repository URL")
        else:
            if actual_origin != expected_origin:
                errors.append(f"{name}: origin does not match the locked repository")

    try:
        head = _run_git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    except GitCommandError:
        head = ""
    if head != source["commit"]:
        errors.append(f"{name}: HEAD does not match the locked commit")

    tag_ref = f"refs/tags/{source['tag']}^{{commit}}"
    try:
        tag_commit = _run_git(repo, "rev-parse", "--verify", tag_ref)
    except GitCommandError:
        tag_commit = ""
    if tag_commit != source["commit"]:
        errors.append(f"{name}: locked tag does not resolve to the locked commit")

    try:
        status = _run_git(
            repo,
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--ignored=matching",
        )
    except GitCommandError:
        errors.append(f"{name}: clean worktree status could not be verified")
    else:
        if status:
            errors.append(
                f"{name}: checkout must be clean (tracked changes plus every untracked or ignored file are forbidden)"
            )

    return errors


def verify_source_lock(lock_path: Path) -> list[str]:
    """Verify every checkout in a Bedolaga source lock without modifying it."""

    path = Path(lock_path)
    if path.is_symlink() or not path.is_file():
        return ["source lock must be an existing regular file"]

    try:
        parsed: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ["source lock must contain valid UTF-8 JSON"]

    if not isinstance(parsed, dict):
        return ["source lock root must be an object"]

    errors: list[str] = []
    keys = set(parsed)
    if keys != LOCK_KEYS:
        missing = sorted(LOCK_KEYS - keys)
        unknown = sorted(keys - LOCK_KEYS)
        if missing:
            errors.append(f"source lock is missing fields: {', '.join(missing)}")
        if unknown:
            errors.append(f"source lock contains unknown fields: {', '.join(unknown)}")

    if parsed.get("schema_version") != LOCK_SCHEMA_VERSION:
        errors.append(f"source lock schema_version must be {LOCK_SCHEMA_VERSION}")

    sources = parsed.get("sources")
    if not isinstance(sources, list) or not sources:
        errors.append("source lock sources must be a non-empty array")
        return errors

    valid_sources: list[tuple[dict[str, str], Path]] = []
    names: set[str] = set()
    directories: set[Path] = set()
    for index, source in enumerate(sources):
        values, repo, shape_errors = _validate_source_shape(
            source,
            index,
            path.parent,
        )
        errors.extend(shape_errors)
        if values is None or repo is None:
            continue
        if values["name"] in names:
            errors.append(f"{values['name']}: duplicate source name")
        else:
            names.add(values["name"])
        if repo in directories:
            errors.append(f"{values['name']}: duplicate source directory")
        else:
            directories.add(repo)
        valid_sources.append((values, repo))

    if errors:
        return errors

    for source, repo in valid_sources:
        errors.extend(_verify_checkout(source, repo))
    return errors


def _default_lock_path() -> Path:
    return Path(__file__).resolve().parents[1] / "infra" / "bedolaga" / "source-lock.json"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail closed unless pinned Bedolaga vendor sources are exact and clean."
    )
    parser.add_argument(
        "lock_path",
        nargs="?",
        type=Path,
        default=_default_lock_path(),
        help="path to source-lock.json",
    )
    args = parser.parse_args(argv)

    errors = verify_source_lock(args.lock_path)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1

    print("Bedolaga vendor sources verified: exact pins and clean checkouts.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
