from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, Table, create_engine, inspect, select


def test_alembic_chain_upgrades_a_clean_database(tmp_path, monkeypatch):
    database_url = f"sqlite:///{(tmp_path / 'res-connect-migrations.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    api_root = Path(__file__).parents[1]
    config = Config(str(api_root / "alembic.ini"))
    config.set_main_option("script_location", str(api_root / "alembic"))
    config.set_main_option("prepend_sys_path", str(api_root / "src"))

    command.upgrade(config, "head")

    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        assert inspector.has_table("telegram_login_requests")
        assert inspector.has_table("telegram_oidc_login_requests")
        oidc_columns = {column["name"] for column in inspector.get_columns("telegram_oidc_login_requests")}
        assert "client_ip_hash" in oidc_columns
        oidc_indexes = {index["name"] for index in inspector.get_indexes("telegram_oidc_login_requests")}
        assert "ix_telegram_oidc_login_requests_client_ip_hash_created_at" in oidc_indexes
        assert "ix_telegram_oidc_login_requests_created_at" in oidc_indexes
        assert inspector.has_table("support_relay_bindings")
        relay_columns = {
            column["name"]
            for column in inspector.get_columns("support_relay_bindings")
        }
        assert relay_columns == {
            "id",
            "group_chat_id",
            "group_message_id",
            "user_chat_id",
            "user_message_id",
            "created_at",
        }
        relay_unique_constraints = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("support_relay_bindings")
        }
        assert "uq_support_relay_bindings_group_message" in relay_unique_constraints
        assert "uq_support_relay_bindings_user_message" in relay_unique_constraints
        relay_indexes = {
            index["name"]
            for index in inspector.get_indexes("support_relay_bindings")
        }
        assert "ix_support_relay_bindings_created_at" in relay_indexes
        assert inspector.has_table("support_relay_deliveries")
        delivery_columns = {
            column["name"]
            for column in inspector.get_columns("support_relay_deliveries")
        }
        assert delivery_columns == {
            "id",
            "group_chat_id",
            "group_message_id",
            "status",
            "lease_token",
            "lease_until",
            "delivered_message_id",
            "created_at",
            "delivered_at",
        }
        delivery_unique_constraints = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("support_relay_deliveries")
        }
        assert "uq_support_relay_deliveries_group_message" in delivery_unique_constraints
        delivery_check_constraints = {
            constraint["name"]
            for constraint in inspector.get_check_constraints("support_relay_deliveries")
        }
        assert "ck_support_relay_deliveries_state" in delivery_check_constraints
        delivery_indexes = {
            index["name"]
            for index in inspector.get_indexes("support_relay_deliveries")
        }
        assert "ix_support_relay_deliveries_created_at" in delivery_indexes
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        assert "first_bot_started_at" in user_columns
        assert "trial_offer_dismissed_at" in user_columns
        assert inspector.has_table("trial_claims")
        trial_claim_columns = {
            column["name"] for column in inspector.get_columns("trial_claims")
        }
        assert trial_claim_columns == {
            "id",
            "user_id",
            "telegram_id",
            "source",
            "state",
            "promo_code_id",
            "duration_hours",
            "device_limit",
            "offered_at",
            "claimed_at",
            "activated_at",
            "expires_at",
            "remnawave_user_uuid",
            "subscription_url",
            "last_error",
            "created_at",
            "updated_at",
        }
        trial_claim_unique_constraints = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("trial_claims")
        }
        assert "uq_trial_claims_user_source" in trial_claim_unique_constraints
        trial_claim_check_constraints = {
            constraint["name"]
            for constraint in inspector.get_check_constraints("trial_claims")
        }
        assert trial_claim_check_constraints == {
            "ck_trial_claims_telegram_id_positive",
            "ck_trial_claims_duration_positive",
            "ck_trial_claims_device_limit_positive",
        }
        trial_claim_indexes = {
            index["name"] for index in inspector.get_indexes("trial_claims")
        }
        assert {
            "ix_trial_claims_state",
            "ix_trial_claims_promo_code_id",
            "ix_trial_claims_expires_at",
        } <= trial_claim_indexes
        assert inspector.has_table("promo_redeem_rate_limits")
        promo_rate_limit_columns = {
            column["name"]
            for column in inspector.get_columns("promo_redeem_rate_limits")
        }
        assert promo_rate_limit_columns == {
            "user_id",
            "window_started_at",
            "attempts",
            "updated_at",
        }
        promo_rate_limit_checks = {
            constraint["name"]
            for constraint in inspector.get_check_constraints(
                "promo_redeem_rate_limits"
            )
        }
        assert "ck_promo_redeem_rate_limits_attempts_nonnegative" in promo_rate_limit_checks
        promo_rate_limit_indexes = {
            index["name"]
            for index in inspector.get_indexes("promo_redeem_rate_limits")
        }
        assert "ix_promo_redeem_rate_limits_updated_at" in promo_rate_limit_indexes
    finally:
        engine.dispose()


def test_trial_claim_migration_backfills_existing_users(tmp_path, monkeypatch):
    database_url = f"sqlite:///{(tmp_path / 'res-connect-trial-claims.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    api_root = Path(__file__).parents[1]
    config = Config(str(api_root / "alembic.ini"))
    config.set_main_option("script_location", str(api_root / "alembic"))
    config.set_main_option("prepend_sys_path", str(api_root / "src"))

    command.upgrade(config, "8b6d3a1e4f20")

    engine = create_engine(database_url)
    created_at = datetime(2026, 1, 10, 12, tzinfo=UTC)
    promo_redeemed_at = created_at + timedelta(hours=3)
    promo_trial_start = created_at + timedelta(hours=4)
    promo_trial_expiry = promo_trial_start + timedelta(days=5)
    trial_start = created_at + timedelta(days=1)
    trial_expiry = trial_start + timedelta(hours=36)
    email_trial_start = created_at + timedelta(days=2)
    email_trial_expiry = email_trial_start + timedelta(hours=27)
    promo_user_id = "10000000-0000-4000-8000-000000000001"
    trial_user_id = "10000000-0000-4000-8000-000000000002"
    email_user_id = "10000000-0000-4000-8000-000000000003"
    ordinary_user_id = "10000000-0000-4000-8000-000000000004"
    promo_id = "20000000-0000-4000-8000-000000000001"

    try:
        with engine.begin() as connection:
            # The authoritative initial migration creates the current metadata even
            # when upgrading only to an older revision. Remove the new objects to
            # reproduce a database that was already at the previous head.
            connection.exec_driver_sql("DROP TABLE promo_redeem_rate_limits")
            connection.exec_driver_sql("DROP TABLE trial_claims")
            connection.exec_driver_sql(
                "ALTER TABLE users DROP COLUMN trial_offer_dismissed_at"
            )
            connection.exec_driver_sql(
                "ALTER TABLE users DROP COLUMN first_bot_started_at"
            )

            metadata = MetaData()
            users = Table("users", metadata, autoload_with=connection)
            tariffs = Table("tariffs", metadata, autoload_with=connection)
            promo_codes = Table("promo_codes", metadata, autoload_with=connection)
            promo_redemptions = Table(
                "promo_redemptions", metadata, autoload_with=connection
            )
            subscriptions = Table("subscriptions", metadata, autoload_with=connection)

            connection.execute(
                tariffs.insert().values(
                    id=900,
                    code="historical-trial",
                    name="Historical trial",
                    description="Migration fixture",
                    duration_days=1,
                    price=0,
                    currency="RUB",
                    device_limit=2,
                    extra_device_price=49,
                    traffic_limit_bytes=None,
                    is_active=True,
                )
            )
            connection.execute(
                users.insert(),
                [
                    {
                        "id": promo_user_id,
                        "telegram_id": 910001,
                        "email": None,
                        "display_name": "Promo historical",
                        "telegram_photo_url": None,
                        "segment": "COMMERCIAL",
                        "status": "ACTIVE",
                        "session_version": 0,
                        "created_at": created_at,
                    },
                    {
                        "id": trial_user_id,
                        "telegram_id": 910002,
                        "email": None,
                        "display_name": "Trial historical",
                        "telegram_photo_url": None,
                        "segment": "COMMERCIAL",
                        "status": "ACTIVE",
                        "session_version": 0,
                        "created_at": created_at,
                    },
                    {
                        "id": email_user_id,
                        "telegram_id": None,
                        "email": "historical@example.com",
                        "display_name": "Email historical",
                        "telegram_photo_url": None,
                        "segment": "COMMERCIAL",
                        "status": "ACTIVE",
                        "session_version": 0,
                        "created_at": created_at,
                    },
                    {
                        "id": ordinary_user_id,
                        "telegram_id": 910004,
                        "email": None,
                        "display_name": "Ordinary historical",
                        "telegram_photo_url": None,
                        "segment": "COMMERCIAL",
                        "status": "ACTIVE",
                        "session_version": 0,
                        "created_at": created_at,
                    },
                ],
            )
            connection.execute(
                promo_codes.insert().values(
                    id=promo_id,
                    code_hash="a" * 64,
                    label="Historical promo",
                    trial_days=5,
                    device_limit=1,
                    max_redemptions=10,
                    redemptions_count=1,
                    is_active=True,
                    expires_at=None,
                    created_at=created_at,
                )
            )
            connection.execute(
                promo_redemptions.insert().values(
                    promo_code_id=promo_id,
                    user_id=promo_user_id,
                    redeemed_at=promo_redeemed_at,
                )
            )
            connection.execute(
                subscriptions.insert(),
                [
                    {
                        "id": "30000000-0000-4000-8000-000000000001",
                        "user_id": promo_user_id,
                        "tariff_id": 900,
                        "status": "TRIAL",
                        "starts_at": promo_trial_start,
                        "expires_at": promo_trial_expiry,
                        "device_limit": 2,
                        "traffic_limit_bytes": None,
                        "used_traffic_bytes": 0,
                    },
                    {
                        "id": "30000000-0000-4000-8000-000000000002",
                        "user_id": trial_user_id,
                        "tariff_id": 900,
                        "status": "TRIAL",
                        "starts_at": trial_start,
                        "expires_at": trial_expiry,
                        "device_limit": 3,
                        "traffic_limit_bytes": None,
                        "used_traffic_bytes": 0,
                    },
                    {
                        "id": "30000000-0000-4000-8000-000000000003",
                        "user_id": email_user_id,
                        "tariff_id": 900,
                        "status": "TRIAL",
                        "starts_at": email_trial_start,
                        "expires_at": email_trial_expiry,
                        "device_limit": 1,
                        "traffic_limit_bytes": None,
                        "used_traffic_bytes": 0,
                    },
                ],
            )

        command.upgrade(config, "c7a6e1d92f40")
        c7_inspector = inspect(engine)
        assert c7_inspector.has_table("promo_redeem_rate_limits")
        assert "ix_promo_redeem_rate_limits_updated_at" in {
            index["name"]
            for index in c7_inspector.get_indexes("promo_redeem_rate_limits")
        }
        command.upgrade(config, "head")

        with engine.connect() as connection:
            metadata = MetaData()
            users = Table("users", metadata, autoload_with=connection)
            trial_claims = Table("trial_claims", metadata, autoload_with=connection)
            saved_users = {
                row.id: row
                for row in connection.execute(
                    select(users.c.id, users.c.first_bot_started_at)
                )
            }
            claims = {
                row.user_id: row
                for row in connection.execute(select(trial_claims))
            }

            assert saved_users[promo_user_id].first_bot_started_at == created_at.replace(
                tzinfo=None
            )
            assert saved_users[trial_user_id].first_bot_started_at == created_at.replace(
                tzinfo=None
            )
            assert saved_users[ordinary_user_id].first_bot_started_at == created_at.replace(
                tzinfo=None
            )
            assert saved_users[email_user_id].first_bot_started_at is None
            assert set(claims) == {promo_user_id, trial_user_id, email_user_id}

            promo_claim = claims[promo_user_id]
            assert promo_claim.telegram_id == 910001
            assert promo_claim.source == "HISTORICAL"
            assert promo_claim.state == "HISTORICAL"
            assert promo_claim.promo_code_id == promo_id
            assert promo_claim.duration_hours == 120
            assert promo_claim.device_limit == 2
            assert promo_claim.claimed_at == promo_redeemed_at.replace(tzinfo=None)
            assert promo_claim.activated_at == promo_trial_start.replace(tzinfo=None)
            assert promo_claim.expires_at == promo_trial_expiry.replace(tzinfo=None)

            trial_claim = claims[trial_user_id]
            assert trial_claim.telegram_id == 910002
            assert trial_claim.promo_code_id is None
            assert trial_claim.duration_hours == 36
            assert trial_claim.device_limit == 3

            email_claim = claims[email_user_id]
            assert email_claim.telegram_id is None
            assert email_claim.duration_hours == 27

        command.downgrade(config, "8b6d3a1e4f20")
        downgraded_inspector = inspect(engine)
        assert not downgraded_inspector.has_table("trial_claims")
        assert not downgraded_inspector.has_table("promo_redeem_rate_limits")
        downgraded_user_columns = {
            column["name"] for column in downgraded_inspector.get_columns("users")
        }
        assert "first_bot_started_at" not in downgraded_user_columns
        assert "trial_offer_dismissed_at" not in downgraded_user_columns
    finally:
        engine.dispose()


def test_support_relay_migration_creates_table_for_an_existing_database(tmp_path, monkeypatch):
    database_url = f"sqlite:///{(tmp_path / 'res-connect-existing.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", database_url)
    api_root = Path(__file__).parents[1]
    config = Config(str(api_root / "alembic.ini"))
    config.set_main_option("script_location", str(api_root / "alembic"))
    config.set_main_option("prepend_sys_path", str(api_root / "src"))

    command.upgrade(config, "f617e2a2b913")
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE support_relay_deliveries")
            connection.exec_driver_sql("DROP TABLE support_relay_bindings")
    finally:
        engine.dispose()

    command.upgrade(config, "head")

    engine = create_engine(database_url)
    try:
        inspector = inspect(engine)
        assert inspector.has_table("support_relay_bindings")
        assert inspector.has_table("support_relay_deliveries")
        relay_indexes = {
            index["name"]
            for index in inspector.get_indexes("support_relay_bindings")
        }
        assert "ix_support_relay_bindings_created_at" in relay_indexes
        delivery_indexes = {
            index["name"]
            for index in inspector.get_indexes("support_relay_deliveries")
        }
        assert "ix_support_relay_deliveries_created_at" in delivery_indexes
    finally:
        engine.dispose()
