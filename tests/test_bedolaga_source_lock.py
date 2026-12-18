from __future__ import annotations

import importlib
import json
import subprocess
from pathlib import Path
from typing import Callable

import pytest


VerifySourceLock = Callable[[Path], list[str]]
PROJECT_ROOT = Path(__file__).resolve().parents[1]
CHECKED_IN_LOCK = PROJECT_ROOT / "infra" / "bedolaga" / "source-lock.json"


@pytest.fixture(scope="module")
def verify_source_lock() -> VerifySourceLock:
    try:
        module = importlib.import_module("scripts.bedolaga_verify_source_lock")
    except ModuleNotFoundError as exc:
        pytest.fail(
            "scripts.bedolaga_verify_source_lock must implement source verification",
            pytrace=False,
        )
        raise AssertionError("unreachable") from exc

    verifier = getattr(module, "verify_source_lock", None)
    if not callable(verifier):
        pytest.fail(
            "scripts.bedolaga_verify_source_lock.verify_source_lock is required",
            pytrace=False,
        )
    return verifier


def run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            f"safe.directory={repo.resolve()}",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        cwd=repo,
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def make_repo(repo: Path, origin: str = "https://github.com/example/demo.git") -> str:
    repo.mkdir(parents=True)
    run_git(repo, "init", "--quiet")
    run_git(repo, "remote", "add", "origin", origin)
    (repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    (repo / "README.md").write_text("pinned source\n", encoding="utf-8")
    run_git(repo, "add", ".gitignore", "README.md")
    run_git(
        repo,
        "-c",
        "user.name=Source Lock Test",
        "-c",
        "user.email=source-lock@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "pinned source",
    )
    commit = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "tag", "v1.0.0", commit)
    return commit


def write_lock(
    lock_path: Path,
    *,
    directory: str = "vendor/demo",
    repository: str = "https://github.com/example/demo.git",
    tag: str = "v1.0.0",
    commit: str,
) -> None:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "sources": [
                    {
                        "name": "demo",
                        "directory": directory,
                        "repository": repository,
                        "tag": tag,
                        "commit": commit,
                        "license": "Test License",
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


@pytest.fixture
def locked_repo(tmp_path: Path) -> tuple[Path, Path, str]:
    lock_path = tmp_path / "infra" / "bedolaga" / "source-lock.json"
    repo = lock_path.parent / "vendor" / "demo"
    commit = make_repo(repo)
    write_lock(lock_path, commit=commit)
    return lock_path, repo, commit


def error_text(errors: list[str]) -> str:
    return "\n".join(errors).lower()


def test_clean_exact_checkout_passes(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
) -> None:
    lock_path, _, _ = locked_repo

    assert verify_source_lock(lock_path) == []


def test_equivalent_trailing_git_suffix_is_normalized(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
) -> None:
    lock_path, _, commit = locked_repo
    write_lock(
        lock_path,
        repository="https://github.com/example/demo/",
        commit=commit,
    )

    assert verify_source_lock(lock_path) == []


def test_missing_checkout_fails_closed(
    verify_source_lock: VerifySourceLock,
    tmp_path: Path,
) -> None:
    lock_path = tmp_path / "infra" / "bedolaga" / "source-lock.json"
    write_lock(lock_path, commit="1" * 40)

    errors = verify_source_lock(lock_path)

    assert errors
    assert "directory" in error_text(errors)


def test_origin_must_match_exact_normalized_repository(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
) -> None:
    lock_path, repo, _ = locked_repo
    run_git(repo, "remote", "set-url", "origin", "https://github.com/attacker/demo.git")

    errors = verify_source_lock(lock_path)

    assert errors
    assert "origin" in error_text(errors)


def test_head_must_match_full_commit(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
) -> None:
    lock_path, _, _ = locked_repo
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["sources"][0]["commit"] = "0" * 40
    lock_path.write_text(json.dumps(lock), encoding="utf-8")

    errors = verify_source_lock(lock_path)

    assert errors
    assert "head" in error_text(errors)


def test_tag_must_resolve_to_pinned_commit(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
) -> None:
    lock_path, _, commit = locked_repo
    write_lock(lock_path, tag="v9.9.9", commit=commit)

    errors = verify_source_lock(lock_path)

    assert errors
    assert "tag" in error_text(errors)


@pytest.mark.parametrize("dirty_kind", ["tracked", "untracked"])
def test_tracked_and_untracked_changes_fail(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
    dirty_kind: str,
) -> None:
    lock_path, repo, _ = locked_repo
    if dirty_kind == "tracked":
        (repo / "README.md").write_text("modified\n", encoding="utf-8")
    else:
        (repo / "unexpected.txt").write_text("untracked\n", encoding="utf-8")

    errors = verify_source_lock(lock_path)

    assert errors
    assert "clean" in error_text(errors)


def test_ignored_untracked_files_fail_closed(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
) -> None:
    lock_path, repo, _ = locked_repo
    (repo / "build.ignored").write_text("local output\n", encoding="utf-8")

    errors = verify_source_lock(lock_path)

    assert errors
    assert "ignored" in error_text(errors)


def test_blanket_gitignore_cannot_hide_sitecustomize_from_build_context(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
) -> None:
    lock_path, repo, _ = locked_repo
    (repo / ".gitignore").write_text("*\n", encoding="utf-8")
    run_git(repo, "add", "-f", ".gitignore")
    run_git(
        repo,
        "-c",
        "user.name=Source Lock Test",
        "-c",
        "user.email=source-lock@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "blanket ignore",
    )
    commit = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "tag", "-f", "v1.0.0", commit)
    write_lock(lock_path, commit=commit)
    (repo / "sitecustomize.py").write_text(
        "raise RuntimeError('must never enter image')\n", encoding="utf-8"
    )

    errors = verify_source_lock(lock_path)

    assert errors
    assert "ignored" in error_text(errors)
    assert "sitecustomize.py" not in error_text(errors)


def test_directory_must_stay_below_lock_directory(
    verify_source_lock: VerifySourceLock,
    locked_repo: tuple[Path, Path, str],
) -> None:
    lock_path, _, commit = locked_repo
    write_lock(lock_path, directory="../../outside", commit=commit)

    errors = verify_source_lock(lock_path)

    assert errors
    assert "outside" in error_text(errors)


def test_checked_in_lock_contains_exact_upstream_pins() -> None:
    lock = json.loads(CHECKED_IN_LOCK.read_text(encoding="utf-8"))

    assert lock == {
        "schema_version": 1,
        "sources": [
            {
                "name": "remnawave-bedolaga-telegram-bot",
                "directory": "vendor/remnawave-bedolaga-telegram-bot",
                "repository": "https://github.com/BEDOLAGA-DEV/remnawave-bedolaga-telegram-bot.git",
                "tag": "v3.65.1",
                "commit": "ec0a2cdddb0801ca2e8f24179416cf67ad2f364a",
                "license": "MIT License with Commons Clause License Condition v1.0",
            },
            {
                "name": "bedolaga-cabinet",
                "directory": "vendor/bedolaga-cabinet",
                "repository": "https://github.com/BEDOLAGA-DEV/bedolaga-cabinet.git",
                "tag": "v1.62.0",
                "commit": "37713d07cffe02c65ae265afdb1091466247cbbf",
                "license": "AGPL-3.0",
            },
        ],
    }


def test_cli_passes_for_checked_in_vendor_sources(capsys: pytest.CaptureFixture[str]) -> None:
    module = importlib.import_module("scripts.bedolaga_verify_source_lock")

    assert module.main([str(CHECKED_IN_LOCK)]) == 0
    assert "verified" in capsys.readouterr().out.lower()
