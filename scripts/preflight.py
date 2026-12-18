from __future__ import annotations

import sys

from sqlalchemy import text

from res_connect_api.config import get_settings
from res_connect_api.database import SessionLocal
from res_connect_api.gateways import HttpRemnawaveGateway


def main() -> None:
    settings = get_settings()
    errors: list[str] = []
    try:
        settings.validate_runtime()
    except ValueError as error:
        errors.append(str(error))
    try:
        with SessionLocal() as session:
            session.execute(text("SELECT 1"))
    except Exception as error:  # noqa: BLE001 - preflight must report infrastructure failures
        errors.append(f"Database check failed: {error.__class__.__name__}")
    if settings.remnawave_mode in {"read_only", "production"}:
        try:
            gateway = HttpRemnawaveGateway(settings)
            users = gateway.list_users()
            print(f"Remnawave read-only check: OK ({len(users)} users visible; no writes performed)")
        except Exception as error:  # noqa: BLE001
            errors.append(f"Remnawave read-only check failed: {error.__class__.__name__}")
    else:
        print("Remnawave check: skipped (mock mode)")
    if errors:
        print("PRE-FLIGHT FAILED")
        for item in errors:
            print(f"- {item}")
        sys.exit(1)
    print("PRE-FLIGHT PASSED")
    print("Payments are disabled; Remnawave writes:", "enabled" if settings.remnawave_write_enabled else "disabled")


if __name__ == "__main__":
    main()
