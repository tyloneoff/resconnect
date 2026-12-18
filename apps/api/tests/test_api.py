from fastapi.testclient import TestClient
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import res_connect_api.main as main
from res_connect_api.auth import create_pkce_code_challenge
from res_connect_api.database import SessionLocal
from res_connect_api.main import app
from sqlalchemy import delete, func, select

from res_connect_api.models import AuditEvent, ConsentGrant, NotificationOutbox, TelegramOIDCLoginRequest, User


def test_health():
    with TestClient(app) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"


def test_admin_can_resolve_support_reference_to_remnawave_profile(monkeypatch):
    support_reference = "RES-ABCDEFGH2345"
    monkeypatch.setattr(main.settings, "manual_link_admin_telegram_ids", "710001")
    monkeypatch.setattr(main.settings, "remnawave_mode", "production")
    monkeypatch.setattr(
        main,
        "remnawave_user_for",
        lambda _session, _user: {
            "uuid": "11111111-1111-4111-8111-111111111111",
            "username": "support_lookup_user",
            "status": "ACTIVE",
            "expireAt": "2030-01-01T00:00:00Z",
            "hwidDeviceLimit": 2,
        },
    )
    with SessionLocal() as session:
        user = User(
            telegram_id=990099,
            display_name="Support lookup user",
            segment="COMMERCIAL",
            status="ACTIVE",
        )
        session.add(user)
        session.flush()
        session.add(
            AuditEvent(
                user_id=user.id,
                event_type="payment.confirmed",
                metadata_json={
                    "support_reference": support_reference,
                    "amount_kopeks": 5900,
                    "period_days": 3,
                },
            )
        )
        session.commit()

    with TestClient(app) as client:
        forbidden = client.post(
            "/api/v1/internal/support-references/lookup",
            headers={"X-Bot-Secret": "local-bot-service-secret"},
            json={
                "actor_telegram_id": 710002,
                "support_reference": support_reference,
            },
        )
        response = client.post(
            "/api/v1/internal/support-references/lookup",
            headers={"X-Bot-Secret": "local-bot-service-secret"},
            json={
                "actor_telegram_id": 710001,
                "support_reference": support_reference,
            },
        )

    assert forbidden.status_code == 403
    assert response.status_code == 200
    payload = response.json()
    assert payload["user"]["telegram_id"] == 990099
    assert payload["payment_event"]["amount_kopeks"] == 5900
    assert payload["payment_event"]["period_days"] == 3
    assert payload["remnawave"] == {
        "found": True,
        "uuid": "11111111-1111-4111-8111-111111111111",
        "username": "support_lookup_user",
        "status": "ACTIVE",
        "expires_at": "2030-01-01T00:00:00Z",
        "device_limit": 2,
    }


def test_verified_hwid_apps_only():
    with TestClient(app) as client:
        response = client.get("/api/v1/client-apps?platform=ios")
        assert response.status_code == 200
        apps = response.json()
        assert apps
        assert "streisand" not in {app["code"] for app in apps}


def test_public_tariffs_match_commercial_offer():
    with TestClient(app) as client:
        response = client.get("/api/v1/tariffs")
        assert response.status_code == 200
        tariffs = {tariff["code"]: tariff for tariff in response.json()}
        assert {
            code: (
                tariff["name"],
                tariff["duration_days"],
                tariff["price"],
                tariff["device_limit"],
                tariff["extra_device_price"],
            )
            for code, tariff in tariffs.items()
        } == {
            "start": ("3 дня", 3, 59.0, 2, 49.0),
            "plus": ("1 месяц", 30, 239.0, 2, 49.0),
            "family": ("3 месяца", 90, 679.0, 2, 49.0),
        }


def test_mock_payment_is_idempotent():
    with TestClient(app) as client:
        payload = {"tariff_code": "plus", "provider_transaction_id": "same-payment"}
        first = client.post("/api/v1/payments/mock/success", json=payload)
        second = client.post("/api/v1/payments/mock/success", json=payload)
        assert first.status_code == 200
        assert second.json()["payment_id"] == first.json()["payment_id"]
        assert first.json()["subscription"]["subscription_url"].startswith("https://demo.vpn.example.com/sub/")


def test_provisioning_is_disabled_by_default():
    with TestClient(app) as client:
        response = client.post("/api/v1/me/provision", headers={"X-Telegram-Id": "998877"})
        assert response.status_code == 503


def test_browser_login_is_confirmed_by_the_bot_and_consumed_once():
    with TestClient(app) as client:
        started = client.post("/api/v1/auth/telegram/start")
        assert started.status_code == 201
        login = started.json()
        assert login["bot_url"].startswith(
            "https://t.me/example_vpn_bot?start=webauth_"
        )
        status_url = f"/api/v1/auth/telegram/status/{login['request_id']}"
        poll_payload = {"poll_secret": login["poll_secret"]}

        pending = client.post(status_url, json=poll_payload)
        assert pending.status_code == 202
        assert pending.json()["status"] == "pending"

        unauthorized = client.post(
            "/api/v1/auth/telegram/approve",
            json={
                "request_id": login["request_id"],
                "telegram_id": 990000,
                "display_name": "Browser user",
            },
        )
        assert unauthorized.status_code == 401

        wrong_poll_secret = client.post(
            status_url,
            json={"poll_secret": "x" * 48},
        )
        assert wrong_poll_secret.status_code == 401

        approved = client.post(
            "/api/v1/auth/telegram/approve",
            headers={"X-Bot-Secret": "local-bot-service-secret"},
            json={
                "request_id": login["request_id"],
                "telegram_id": 990000,
                "display_name": "Browser user",
            },
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved"

        authenticated = client.post(status_url, json=poll_payload)
        assert authenticated.status_code == 200
        assert authenticated.json()["user"]["telegram_id"] == 990000
        assert isinstance(authenticated.json()["access_token"], str)

        replay = client.post(status_url, json=poll_payload)
        assert replay.status_code == 410


def test_telegram_oidc_login_uses_pkce_browser_binding_and_one_time_handoff(monkeypatch):
    monkeypatch.setattr(main.settings, "telegram_oidc_enabled", True)
    monkeypatch.setattr(main.settings, "telegram_oidc_client_id", "123456")
    monkeypatch.setattr(main.settings, "telegram_oidc_client_secret", "x" * 32)
    exchanged: dict[str, str] = {}

    def exchange(*, code: str, code_verifier: str, expected_nonce: str) -> dict:
        exchanged.update(
            {
                "code": code,
                "code_verifier": code_verifier,
                "nonce": expected_nonce,
            }
        )
        return {
            "id": 990888,
            "name": "OIDC browser user",
            "picture": "https://example.test/avatar.png",
        }

    monkeypatch.setattr(main, "exchange_telegram_oidc_code", exchange)
    with TestClient(app) as client:
        started = client.post("/api/v1/auth/telegram/oidc/start")
        assert started.status_code == 201
        authorization_url = started.json()["authorization_url"]
        parsed = urlsplit(authorization_url)
        query = parse_qs(parsed.query)
        assert parsed.scheme == "https"
        assert parsed.netloc == "oauth.telegram.org"
        assert query["client_id"] == ["123456"]
        assert query["redirect_uri"] == [main.settings.telegram_oidc_redirect_uri]
        assert query["response_type"] == ["code"]
        assert query["scope"] == ["openid profile"]
        assert query["code_challenge_method"] == ["S256"]
        assert len(query["state"][0]) >= 32
        with SessionLocal() as session:
            login_request = session.scalar(
                select(TelegramOIDCLoginRequest).where(
                    TelegramOIDCLoginRequest.state_hash == main.token_hash(query["state"][0]),
                )
            )
            assert login_request is not None
            assert create_pkce_code_challenge(login_request.code_verifier) == query["code_challenge"][0]

        callback = client.get(
            "/api/v1/auth/telegram/oidc/callback",
            params={"state": query["state"][0], "code": "telegram-code"},
            follow_redirects=False,
        )
        assert callback.status_code == 303
        assert exchanged["code"] == "telegram-code"
        assert exchanged["nonce"] == query["nonce"][0]
        assert create_pkce_code_challenge(exchanged["code_verifier"]) == query["code_challenge"][0]
        with SessionLocal() as session:
            completed_request = session.scalar(
                select(TelegramOIDCLoginRequest).where(
                    TelegramOIDCLoginRequest.state_hash == main.token_hash(query["state"][0]),
                )
            )
            assert completed_request is not None
            assert completed_request.code_verifier == ""

        return_fragment = parse_qs(urlsplit(callback.headers["location"]).fragment)
        handoff = return_fragment["telegram_oidc"][0]
        authenticated = client.post(
            "/api/v1/auth/telegram/oidc/consume",
            json={"handoff": handoff},
        )
        assert authenticated.status_code == 200
        assert authenticated.json()["user"]["telegram_id"] == 990888
        assert authenticated.json()["user"]["telegram_photo_url"] == "https://example.test/avatar.png"

        replay = client.post(
            "/api/v1/auth/telegram/oidc/consume",
            json={"handoff": handoff},
        )
        assert replay.status_code == 410


def test_telegram_oidc_callback_rejects_a_request_from_another_browser(monkeypatch):
    monkeypatch.setattr(main.settings, "telegram_oidc_enabled", True)
    monkeypatch.setattr(main.settings, "telegram_oidc_client_id", "123456")
    monkeypatch.setattr(main.settings, "telegram_oidc_client_secret", "x" * 32)
    exchanged = False

    def exchange(**_kwargs):
        nonlocal exchanged
        exchanged = True
        raise AssertionError("Browser binding must be checked before token exchange")

    monkeypatch.setattr(main, "exchange_telegram_oidc_code", exchange)
    with TestClient(app) as initiating_browser:
        started = initiating_browser.post("/api/v1/auth/telegram/oidc/start")
        state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]
    with TestClient(app) as another_browser:
        callback = another_browser.get(
            "/api/v1/auth/telegram/oidc/callback",
            params={"state": state, "code": "telegram-code"},
            follow_redirects=False,
        )
        assert callback.status_code == 303
        assert parse_qs(urlsplit(callback.headers["location"]).fragment) == {
            "telegram_oidc_error": ["invalid"],
        }
    assert exchanged is False


def test_telegram_oidc_start_rate_limit_does_not_insert_rejected_request(monkeypatch):
    monkeypatch.setattr(main.settings, "telegram_oidc_enabled", True)
    monkeypatch.setattr(main.settings, "telegram_oidc_client_id", "123456")
    monkeypatch.setattr(main.settings, "telegram_oidc_client_secret", "x" * 32)
    monkeypatch.setattr(main.settings, "telegram_oidc_start_max_requests_per_15m", 1)
    monkeypatch.setattr(main.settings, "telegram_oidc_max_starts_per_15m", 10)
    with SessionLocal() as session:
        session.execute(delete(TelegramOIDCLoginRequest))
        session.commit()

    same_client = {main.TELEGRAM_OIDC_CLIENT_IP_HEADER: "198.51.100.24"}
    other_client = {main.TELEGRAM_OIDC_CLIENT_IP_HEADER: "198.51.100.25"}
    with TestClient(app) as client:
        assert client.post("/api/v1/auth/telegram/oidc/start", headers=same_client).status_code == 201
        rejected = client.post("/api/v1/auth/telegram/oidc/start", headers=same_client)
        assert rejected.status_code == 429
        assert rejected.headers["retry-after"] == "900"
        assert client.post("/api/v1/auth/telegram/oidc/start", headers=other_client).status_code == 201

    with SessionLocal() as session:
        assert session.scalar(select(func.count(TelegramOIDCLoginRequest.id))) == 2


def test_telegram_oidc_start_global_limit_retains_failed_request(monkeypatch):
    monkeypatch.setattr(main.settings, "telegram_oidc_enabled", True)
    monkeypatch.setattr(main.settings, "telegram_oidc_client_id", "123456")
    monkeypatch.setattr(main.settings, "telegram_oidc_client_secret", "x" * 32)
    monkeypatch.setattr(main.settings, "telegram_oidc_start_max_requests_per_15m", 10)
    monkeypatch.setattr(main.settings, "telegram_oidc_max_starts_per_15m", 1)
    with SessionLocal() as session:
        session.execute(delete(TelegramOIDCLoginRequest))
        session.commit()

    def exchange(**_kwargs):
        raise main.AuthenticationError("invalid Telegram test code")

    monkeypatch.setattr(main, "exchange_telegram_oidc_code", exchange)
    with TestClient(app) as client:
        first = client.post(
            "/api/v1/auth/telegram/oidc/start",
            headers={main.TELEGRAM_OIDC_CLIENT_IP_HEADER: "198.51.100.31"},
        )
        assert first.status_code == 201
        state = parse_qs(urlsplit(first.json()["authorization_url"]).query)["state"][0]
        callback = client.get(
            "/api/v1/auth/telegram/oidc/callback",
            params={"state": state, "code": "bad-code"},
            follow_redirects=False,
        )
        assert callback.status_code == 303
        assert parse_qs(urlsplit(callback.headers["location"]).fragment) == {
            "telegram_oidc_error": ["failed"],
        }
        rejected = client.post(
            "/api/v1/auth/telegram/oidc/start",
            headers={main.TELEGRAM_OIDC_CLIENT_IP_HEADER: "198.51.100.32"},
        )
        assert rejected.status_code == 429
        assert rejected.headers["retry-after"] == "900"

    with SessionLocal() as session:
        assert session.scalar(select(func.count(TelegramOIDCLoginRequest.id))) == 1


def test_telegram_oidc_start_global_limit_retains_consumed_request(monkeypatch):
    monkeypatch.setattr(main.settings, "telegram_oidc_enabled", True)
    monkeypatch.setattr(main.settings, "telegram_oidc_client_id", "123456")
    monkeypatch.setattr(main.settings, "telegram_oidc_client_secret", "x" * 32)
    monkeypatch.setattr(main.settings, "telegram_oidc_start_max_requests_per_15m", 10)
    monkeypatch.setattr(main.settings, "telegram_oidc_max_starts_per_15m", 1)
    with SessionLocal() as session:
        session.execute(delete(TelegramOIDCLoginRequest))
        session.commit()

    monkeypatch.setattr(
        main,
        "exchange_telegram_oidc_code",
        lambda **_kwargs: {"id": 990889, "name": "OIDC rate-limit user"},
    )
    with TestClient(app) as client:
        first = client.post(
            "/api/v1/auth/telegram/oidc/start",
            headers={main.TELEGRAM_OIDC_CLIENT_IP_HEADER: "198.51.100.41"},
        )
        assert first.status_code == 201
        state = parse_qs(urlsplit(first.json()["authorization_url"]).query)["state"][0]
        callback = client.get(
            "/api/v1/auth/telegram/oidc/callback",
            params={"state": state, "code": "valid-code"},
            follow_redirects=False,
        )
        assert callback.status_code == 303
        handoff = parse_qs(urlsplit(callback.headers["location"]).fragment)["telegram_oidc"][0]
        assert client.post("/api/v1/auth/telegram/oidc/consume", json={"handoff": handoff}).status_code == 200
        rejected = client.post(
            "/api/v1/auth/telegram/oidc/start",
            headers={main.TELEGRAM_OIDC_CLIENT_IP_HEADER: "198.51.100.42"},
        )
        assert rejected.status_code == 429

    with SessionLocal() as session:
        request = session.scalar(select(TelegramOIDCLoginRequest))
        assert request is not None
        assert request.status == "CONSUMED"


def test_telegram_oidc_start_prunes_ledger_records_outside_rate_window(monkeypatch):
    monkeypatch.setattr(main.settings, "telegram_oidc_enabled", True)
    monkeypatch.setattr(main.settings, "telegram_oidc_client_id", "123456")
    monkeypatch.setattr(main.settings, "telegram_oidc_client_secret", "x" * 32)
    monkeypatch.setattr(main.settings, "telegram_oidc_start_max_requests_per_15m", 10)
    monkeypatch.setattr(main.settings, "telegram_oidc_max_starts_per_15m", 1)
    with SessionLocal() as session:
        session.execute(delete(TelegramOIDCLoginRequest))
        session.commit()

    with TestClient(app) as client:
        first = client.post(
            "/api/v1/auth/telegram/oidc/start",
            headers={main.TELEGRAM_OIDC_CLIENT_IP_HEADER: "198.51.100.51"},
        )
        assert first.status_code == 201
        with SessionLocal() as session:
            old_request = session.scalar(select(TelegramOIDCLoginRequest))
            assert old_request is not None
            old_request.created_at = main.now_utc() - timedelta(minutes=16)
            session.commit()
        replacement = client.post(
            "/api/v1/auth/telegram/oidc/start",
            headers={main.TELEGRAM_OIDC_CLIENT_IP_HEADER: "198.51.100.52"},
        )
        assert replacement.status_code == 201

    with SessionLocal() as session:
        assert session.scalar(select(func.count(TelegramOIDCLoginRequest.id))) == 1


def test_telegram_oidc_start_requires_caddy_client_address_in_production(monkeypatch):
    monkeypatch.setattr(main.settings, "app_env", "production")
    monkeypatch.setattr(main.settings, "telegram_oidc_enabled", True)
    monkeypatch.setattr(main.settings, "telegram_oidc_client_id", "123456")
    monkeypatch.setattr(main.settings, "telegram_oidc_client_secret", "x" * 32)
    monkeypatch.setattr(type(main.settings), "validate_runtime", lambda _settings: None)
    with SessionLocal() as session:
        session.execute(delete(TelegramOIDCLoginRequest))
        session.commit()

    with TestClient(app) as client:
        unavailable = client.post("/api/v1/auth/telegram/oidc/start")
        assert unavailable.status_code == 503

    with SessionLocal() as session:
        assert session.scalar(select(func.count(TelegramOIDCLoginRequest.id))) == 0


def test_confirmed_email_can_sign_in_without_telegram():
    with SessionLocal() as session:
        session.add(User(telegram_id=990001, display_name="Email user", email="cabinet@example.com"))
        session.commit()

    with TestClient(app) as client:
        started = client.post("/api/v1/auth/email/start", json={"email": "CABINET@example.com"})
        assert started.status_code == 200
        payload = started.json()
        assert isinstance(payload.get("request_id"), str)
        verified = client.post(
            "/api/v1/auth/email/verify",
            json={"request_id": payload["request_id"], "code": payload["demo_code"]},
        )
        assert verified.status_code == 200
        session_payload = verified.json()
        assert session_payload["user"]["email"] == "cabinet@example.com"
        current = client.get(
            "/api/v1/auth/session",
            headers={"Authorization": f"Bearer {session_payload['access_token']}"},
        )
        assert current.status_code == 200
        assert current.json()["checkout_authorized"] is False


def test_logout_revokes_the_previous_session_token():
    with SessionLocal() as session:
        user = User(telegram_id=990002, display_name="Logout user")
        session.add(user)
        session.commit()
        user_id = user.id

    with TestClient(app) as client:
        authenticated = client.post(
            "/api/v1/auth/telegram",
            json={"telegram_id": 990002, "display_name": "Logout user"},
        )
        assert authenticated.status_code == 200
        token = authenticated.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204
        revoked = client.get("/api/v1/auth/session", headers=headers)
        assert revoked.status_code == 401
        assert revoked.json()["detail"] == "Session has been revoked"

    with SessionLocal() as session:
        assert session.get(User, user_id).session_version == 1


def test_logout_immediately_revokes_an_already_minted_checkout_token():
    with TestClient(app) as client:
        with SessionLocal() as session:
            user = User(telegram_id=990012, display_name="Checkout logout user")
            session.add(user)
            session.flush()
            for document_type, document_version in (
                ("terms", main.settings.terms_version),
                ("privacy", main.settings.privacy_version),
                ("personal_data", main.settings.personal_data_consent_version),
            ):
                session.add(
                    ConsentGrant(
                        user_id=user.id,
                        document_type=document_type,
                        document_version=document_version,
                    )
                )
            session.commit()

        authenticated = client.post(
            "/api/v1/auth/telegram",
            json={"telegram_id": 990012, "display_name": "Checkout logout user"},
        )
        assert authenticated.status_code == 200
        payload = authenticated.json()
        assert payload["checkout_authorized"] is True
        checkout_token = payload["checkout_token"]
        introspection_headers = {
            "X-Checkout-Auth-Secret": main.settings.checkout_auth_secret,
        }

        active = client.post(
            "/api/v1/internal/checkout-token/introspect",
            headers=introspection_headers,
            json={"checkout_token": checkout_token},
        )
        assert active.status_code == 200
        assert active.json() == {"active": True, "telegram_id": 990012}

        session_headers = {"Authorization": f"Bearer {payload['access_token']}"}
        assert client.post("/api/v1/auth/logout", headers=session_headers).status_code == 204

        revoked = client.post(
            "/api/v1/internal/checkout-token/introspect",
            headers=introspection_headers,
            json={"checkout_token": checkout_token},
        )
        assert revoked.status_code == 401
        assert revoked.json()["detail"] == "Checkout authorization is no longer active"


def test_checkout_token_introspection_requires_the_internal_secret():
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/internal/checkout-token/introspect",
            json={"checkout_token": "x" * 64},
        )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid checkout introspection secret"


def test_suspension_immediately_revokes_an_already_minted_checkout_token():
    with TestClient(app) as client:
        with SessionLocal() as session:
            user = User(telegram_id=990013, display_name="Checkout suspended user")
            session.add(user)
            session.flush()
            for document_type, document_version in (
                ("terms", main.settings.terms_version),
                ("privacy", main.settings.privacy_version),
                ("personal_data", main.settings.personal_data_consent_version),
            ):
                session.add(
                    ConsentGrant(
                        user_id=user.id,
                        document_type=document_type,
                        document_version=document_version,
                    )
                )
            session.commit()
            user_id = user.id

        authenticated = client.post(
            "/api/v1/auth/telegram",
            json={"telegram_id": 990013, "display_name": "Checkout suspended user"},
        )
        assert authenticated.status_code == 200
        checkout_token = authenticated.json()["checkout_token"]

        with SessionLocal() as session:
            user = session.get(User, user_id)
            assert user is not None
            user.status = "SUSPENDED"
            session.commit()

        revoked = client.post(
            "/api/v1/internal/checkout-token/introspect",
            headers={"X-Checkout-Auth-Secret": main.settings.checkout_auth_secret},
            json={"checkout_token": checkout_token},
        )

    assert revoked.status_code == 401
    assert revoked.json()["detail"] == "Checkout authorization is no longer active"


def test_suspended_user_cannot_mint_session_or_checkout_token():
    with SessionLocal() as session:
        session.add(
            User(
                telegram_id=990003,
                display_name="Suspended user",
                status="SUSPENDED",
            )
        )
        session.commit()

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/telegram",
            json={"telegram_id": 990003, "display_name": "Suspended user"},
        )
        assert response.status_code == 403
        assert response.json()["detail"] == "Account is suspended"


def test_email_login_rate_limit_is_identical_for_known_and_unknown_addresses():
    known_email = "rate-known@example.com"
    unknown_email = "rate-unknown@example.com"
    with SessionLocal() as session:
        session.add(
            User(
                telegram_id=990004,
                display_name="Rate limited user",
                email=known_email,
            )
        )
        session.commit()

    with TestClient(app) as client:
        for email in (known_email, unknown_email):
            statuses = [
                client.post("/api/v1/auth/email/start", json={"email": email}).status_code
                for _ in range(4)
            ]
            assert statuses == [200, 200, 200, 429]


def test_real_payment_event_queues_telegram_and_email_once():
    with SessionLocal() as session:
        session.add(
            User(
                telegram_id=990005,
                display_name="Payment user",
                email="payment-user@example.com",
            )
        )
        session.commit()

    payload = {
        "telegram_id": 990005,
        "event_type": "payment.confirmed",
        "support_reference": "RES-ABCDEFGH2345",
        "amount_kopeks": 28_800,
        "period_days": 30,
        "additional_devices": 1,
    }
    headers = {"X-Payment-Event-Secret": "local-payment-event-secret"}
    with TestClient(app) as client:
        first = client.post("/api/v1/internal/payment-events", json=payload, headers=headers)
        replay = client.post("/api/v1/internal/payment-events", json=payload, headers=headers)
        assert first.status_code == 200
        assert first.json()["queued"] == 2
        assert replay.status_code == 200
        assert replay.json()["queued"] == 0

    with SessionLocal() as session:
        rows = session.scalars(
            select(NotificationOutbox).where(
                NotificationOutbox.event_type == "payment.confirmed",
                NotificationOutbox.body.contains("RES-ABCDEFGH2345"),
            )
        ).all()
        assert {row.channel for row in rows} == {"TELEGRAM", "EMAIL"}


def test_device_addon_payment_event_keeps_period_separate():
    telegram_id = 990015
    support_reference = "RES-BCDEFGHJ2345"
    with SessionLocal() as session:
        session.add(User(telegram_id=telegram_id, display_name="Addon user"))
        session.commit()

    payload = {
        "telegram_id": telegram_id,
        "event_type": "payment.device_addon.confirmed",
        "support_reference": support_reference,
        "amount_kopeks": 9_800,
        "period_days": 0,
        "purchase_kind": "DEVICE_ADDON",
        "additional_devices": 2,
    }
    headers = {"X-Payment-Event-Secret": "local-payment-event-secret"}
    with TestClient(app) as client:
        response = client.post("/api/v1/internal/payment-events", json=payload, headers=headers)
        invalid_period = client.post(
            "/api/v1/internal/payment-events",
            json={**payload, "period_days": 30},
            headers=headers,
        )
        invalid_amount = client.post(
            "/api/v1/internal/payment-events",
            json={**payload, "amount_kopeks": 9_799},
            headers=headers,
        )

    assert response.status_code == 200
    assert response.json()["queued"] == 1
    assert invalid_period.status_code == 400
    assert invalid_amount.status_code == 400
    with SessionLocal() as session:
        notice = session.scalar(
            select(NotificationOutbox).where(
                NotificationOutbox.event_type == "payment.device_addon.confirmed",
                NotificationOutbox.recipient == str(telegram_id),
            )
        )
        audit = session.scalar(
            select(AuditEvent).where(
                AuditEvent.event_type == "payment.device_addon.confirmed",
                AuditEvent.metadata_json["support_reference"].as_string() == support_reference,
            )
        )
        assert notice is not None
        assert "Лимит увеличен на 2, срок не изменён" in notice.body
        assert audit is not None
        assert audit.metadata_json["purchase_kind"] == "DEVICE_ADDON"
        assert audit.metadata_json["additional_devices"] == 2
