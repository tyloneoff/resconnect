from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory


_test_directory = TemporaryDirectory(prefix="res-connect-tests-")
_database_path = Path(_test_directory.name) / "res_connect_test.db"

os.environ["APP_ENV"] = "test"
os.environ["DEMO_MODE"] = "true"
os.environ["DATABASE_URL"] = f"sqlite:///{_database_path.as_posix()}"
os.environ["PAYMENT_PROVIDER"] = "mock"
os.environ["PAYMENTS_ENABLED"] = "false"
os.environ["REMNAWAVE_MODE"] = "mock"
os.environ["REMNAWAVE_WRITE_ENABLED"] = "false"


def pytest_sessionfinish() -> None:
    from res_connect_api.database import engine

    engine.dispose()
    _test_directory.cleanup()
