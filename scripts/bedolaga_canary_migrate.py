from __future__ import annotations

import asyncio
import importlib
import os
import sys
from collections.abc import Mapping
from typing import Final


PINNED_BEDOLAGA_COMMIT: Final = "ec0a2cdddb0801ca2e8f24179416cf67ad2f364a"
INERT_MIGRATION_BOT_TOKEN: Final = (
    "99999:migration_only_inert_token_never_sent_abcdefghijk"
)
REQUIRED_VALUES: Final = {
    "BEDOLAGA_SOURCE_COMMIT": PINNED_BEDOLAGA_COMMIT,
    "VCS_REF": PINNED_BEDOLAGA_COMMIT,
    "CANARY_SCHEMA_INIT": "true",
    "DATABASE_MODE": "postgresql",
    "POSTGRES_HOST": "postgres",
    "POSTGRES_PORT": "5432",
    "POSTGRES_DB": "bedolaga_canary",
    "POSTGRES_USER": "bedolaga_canary",
    "BOT_TOKEN": INERT_MIGRATION_BOT_TOKEN,
}
EMPTY_EXTERNAL_VALUES: Final = (
    "DATABASE_URL",
    "REMNAWAVE_API_URL",
    "REMNAWAVE_API_KEY",
    "REMNAWAVE_SECRET_KEY",
    "REMNAWAVE_USERNAME",
    "REMNAWAVE_PASSWORD",
    "REMNAWAVE_CADDY_TOKEN",
)
FORBIDDEN_RUNTIME_MODULES: Final = ("main", "app.bot")


def validate_migration_environment(values: Mapping[str, str]) -> list[str]:
    """Validate a secret-minimal one-shot schema-init environment."""

    errors: list[str] = []
    for key, expected in REQUIRED_VALUES.items():
        if values.get(key, "") != expected:
            errors.append(f"{key} must match the pinned schema-init value")

    password = values.get("POSTGRES_PASSWORD", "")
    if (
        not password
        or password == "secure_password_123"
        or "replace-with" in password.lower()
        or "change-me" in password.lower()
    ):
        errors.append("POSTGRES_PASSWORD must be the dedicated canary credential")

    for key in EMPTY_EXTERNAL_VALUES:
        if values.get(key, ""):
            errors.append(f"{key} must be empty during schema init")
    return errors


def _assert_bot_runtime_absent() -> None:
    if any(name in sys.modules for name in FORBIDDEN_RUNTIME_MODULES):
        raise RuntimeError("bot runtime was imported during schema init")


async def run_schema_init(values: Mapping[str, str]) -> None:
    errors = validate_migration_environment(values)
    if errors:
        raise RuntimeError("schema-init environment failed closed")

    _assert_bot_runtime_absent()
    migration_module = importlib.import_module("app.database.migrations")
    _assert_bot_runtime_absent()
    upgrade = getattr(migration_module, "run_alembic_upgrade", None)
    if not callable(upgrade):
        raise RuntimeError("pinned migration entrypoint is unavailable")
    await upgrade()
    _assert_bot_runtime_absent()


def main() -> int:
    try:
        asyncio.run(run_schema_init(dict(os.environ)))
    except Exception:
        print("Bedolaga canary schema init refused to run safely.")
        return 1
    print("Bedolaga canary schema init completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
