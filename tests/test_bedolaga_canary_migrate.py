from __future__ import annotations

import asyncio
import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts import bedolaga_canary_migrate as migrate


def safe_environment() -> dict[str, str]:
    return {
        "BEDOLAGA_SOURCE_COMMIT": migrate.PINNED_BEDOLAGA_COMMIT,
        "VCS_REF": migrate.PINNED_BEDOLAGA_COMMIT,
        "CANARY_SCHEMA_INIT": "true",
        "DATABASE_MODE": "postgresql",
        "DATABASE_URL": "",
        "POSTGRES_HOST": "postgres",
        "POSTGRES_PORT": "5432",
        "POSTGRES_DB": "bedolaga_canary",
        "POSTGRES_USER": "bedolaga_canary",
        "POSTGRES_PASSWORD": "dedicated-canary-postgres-password",
        "BOT_TOKEN": migrate.INERT_MIGRATION_BOT_TOKEN,
        "REMNAWAVE_API_URL": "",
        "REMNAWAVE_API_KEY": "",
    }


def test_schema_init_environment_is_exact_and_secret_minimal() -> None:
    assert migrate.validate_migration_environment(safe_environment()) == []

    for key, unsafe in (
        ("BEDOLAGA_SOURCE_COMMIT", "0" * 40),
        ("VCS_REF", "0" * 40),
        ("CANARY_SCHEMA_INIT", "false"),
        ("DATABASE_MODE", "sqlite"),
        ("DATABASE_URL", "postgresql://legacy-db/res_connect"),
        ("POSTGRES_HOST", "production-db"),
        ("POSTGRES_DB", "remnawave_bot"),
        ("POSTGRES_USER", "remnawave_user"),
        ("POSTGRES_PASSWORD", "secure_password_123"),
        ("BOT_TOKEN", "987654321:production_token_must_not_enter_migration"),
        ("REMNAWAVE_API_URL", "https://admin.vpn.example.com"),
        ("REMNAWAVE_API_KEY", "production-key"),
    ):
        values = safe_environment()
        values[key] = unsafe
        assert migrate.validate_migration_environment(values), key


def test_schema_init_imports_only_the_pinned_migration_module(monkeypatch) -> None:
    async def scenario() -> None:
        upgrade = AsyncMock()
        imported: list[str] = []

        def fake_import(name: str) -> object:
            imported.append(name)
            if name in {"main", "app.bot"}:
                raise AssertionError("bot runtime must not be imported")
            assert name == "app.database.migrations"
            return SimpleNamespace(run_alembic_upgrade=upgrade)

        monkeypatch.setattr(migrate.importlib, "import_module", fake_import)

        await migrate.run_schema_init(safe_environment())

        assert imported == ["app.database.migrations"]
        upgrade.assert_awaited_once_with()

    asyncio.run(scenario())


def test_schema_init_fails_if_migration_import_loads_bot_runtime(monkeypatch) -> None:
    async def scenario() -> None:
        upgrade = AsyncMock()

        def fake_import(_name: str) -> object:
            sys.modules["app.bot"] = SimpleNamespace()
            return SimpleNamespace(run_alembic_upgrade=upgrade)

        monkeypatch.setattr(migrate.importlib, "import_module", fake_import)
        try:
            with pytest.raises(RuntimeError, match="bot runtime"):
                await migrate.run_schema_init(safe_environment())
        finally:
            sys.modules.pop("app.bot", None)

        upgrade.assert_not_awaited()

    asyncio.run(scenario())


def test_schema_init_source_has_no_bot_setup_or_main_entrypoint() -> None:
    source = inspect.getsource(migrate)
    assert "setup_bot" not in source
    assert "main.py" not in source
    assert 'import_module("main")' not in source
    assert 'import_module("app.bot")' not in source
    assert 'import_module("app.database.migrations")' in source
    assert "run_alembic_upgrade" in source


def test_schema_init_cli_hides_unexpected_driver_errors(monkeypatch, capsys) -> None:
    async def fail_sensitively(_values: object) -> None:
        raise Exception("postgresql://user:secret@legacy-db/res_connect")

    monkeypatch.setattr(migrate, "run_schema_init", fail_sensitively)

    assert migrate.main() == 1
    output = capsys.readouterr().out
    assert "refused to run safely" in output
    assert "secret" not in output


def test_compose_schema_init_reuses_prebuilt_exact_image_without_bot_secrets() -> None:
    root = Path(__file__).resolve().parents[1]
    compose_path = root / "infra" / "bedolaga" / "docker-compose.canary.yml"
    source = compose_path.read_text(encoding="utf-8")

    assert "image: res-connect-bedolaga:v3.65.1" in source
    assert "bedolaga_canary_migrate.py" in source

    # Docker Compose is available in CI/dev here; JSON config gives us a robust
    # assertion without adding a YAML parser dependency to the repository.
    import shutil
    import subprocess

    docker = shutil.which("docker")
    if docker is None:
        return
    try:
        result = subprocess.run(
            [
                docker,
                "compose",
                "-f",
                str(compose_path),
                "--profile",
                "schema-init",
                "config",
                "--no-interpolate",
                "--format",
                "json",
            ],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    bot = config["services"]["bot"]
    schema_init = config["services"]["schema-init"]
    assert bot["image"] == "res-connect-bedolaga:v3.65.1"
    assert "build" in bot
    assert schema_init["image"] == "res-connect-bedolaga:v3.65.1"
    assert "build" not in schema_init
    assert "env_file" not in schema_init
    assert schema_init["profiles"] == ["schema-init"]
    assert schema_init["networks"] == {"schema-init": None}
    assert config["networks"]["schema-init"]["internal"] is True
