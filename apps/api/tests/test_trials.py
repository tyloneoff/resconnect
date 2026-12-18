from datetime import timedelta
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from res_connect_api import main, services
from res_connect_api.database import SessionLocal
from res_connect_api.main import app
from res_connect_api.models import (
    ConsentGrant,
    NotificationOutbox,
    PromoCode,
    PromoRedeemRateLimit,
    PromoRedemption,
    RemnawaveUserMapping,
    Subscription,
    SubscriptionStatus,
    Tariff,
    TrialClaim,
    User,
    UserSegment,
    now_utc,
)
from res_connect_api.services import promo_code_hash


BOT_SECRET = {"X-Bot-Secret": "local-bot-service-secret"}


def _accept_current_consents(telegram_id: int) -> User:
    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        assert user is not None
        for document_type, version in (
            ("terms", main.settings.terms_version),
            ("privacy", main.settings.privacy_version),
            ("personal_data", main.settings.personal_data_consent_version),
        ):
            session.add(
                ConsentGrant(
                    user_id=user.id,
                    document_type=document_type,
                    document_version=version,
                )
            )
        session.commit()
        return user


def _active_response(payload: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "claim_id": payload["claim_id"],
            "state": "ACTIVE",
            "telegram_id": payload["telegram_id"],
            "source": payload["source"],
            "expires_at": (now_utc() + timedelta(hours=payload["duration_hours"])).isoformat(),
            "remnawave_user_uuid": str(uuid4()),
            "subscription_url": f"https://sub.example/{payload['claim_id']}",
        },
    )


def test_trial_fulfillment_client_does_not_inherit_environment_proxies(monkeypatch):
    observed: dict = {}

    class FakeClient:
        def __init__(self, **kwargs):
            observed["client"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def post(self, url: str, **kwargs) -> httpx.Response:
            observed["post"] = {"url": url, **kwargs}
            return httpx.Response(200)

    monkeypatch.setattr(services.httpx, "Client", FakeClient)
    response = services._post_trial_fulfillment(
        "http://res-connect-trial-api:8080/internal/res-connect/trials/fulfill",
        trial_fulfillment_secret="internal-secret",
        payload={"claim_id": "claim"},
        timeout_seconds=12,
    )

    assert response.status_code == 200
    assert observed["client"] == {
        "timeout": 12,
        "follow_redirects": False,
        "trust_env": False,
    }
    assert observed["post"] == {
        "url": "http://res-connect-trial-api:8080/internal/res-connect/trials/fulfill",
        "headers": {"X-Trial-Fulfillment-Secret": "internal-secret"},
        "json": {"claim_id": "claim"},
    }


def test_bot_start_requires_exact_internal_secret():
    telegram_id = 991100
    with TestClient(app) as client:
        missing = client.post(
            "/api/v1/internal/bot-start",
            json={"telegram_id": telegram_id, "display_name": "Unauthorized"},
        )
        wrong = client.post(
            "/api/v1/internal/bot-start",
            headers={"X-Bot-Secret": "wrong"},
            json={"telegram_id": telegram_id, "display_name": "Unauthorized"},
        )

    assert missing.status_code == wrong.status_code == 401
    with SessionLocal() as session:
        assert session.scalar(select(User).where(User.telegram_id == telegram_id)) is None


def test_disabled_bot_start_records_first_start_without_creating_a_claim(monkeypatch):
    telegram_id = 991101
    monkeypatch.setattr(main.settings, "trials_enabled", False)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Staged user"},
        )

    assert response.status_code == 200
    assert response.json()["trial"]["state"] == "NONE"
    assert response.json()["trial"]["reason"] == "DISABLED"
    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        assert user is not None and user.first_bot_started_at is not None
        assert session.scalar(select(TrialClaim).where(TrialClaim.user_id == user.id)) is None


def test_claim_and_promo_require_current_legal_consents(monkeypatch):
    telegram_id = 991108
    code = "CONSENT-FIRST"
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Consent user"},
        )
        with SessionLocal() as session:
            promo = PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Consent",
                trial_days=1,
                device_limit=2,
                max_redemptions=1,
            )
            session.add(promo)
            session.commit()
            promo_id = promo.id
        headers = {"X-Telegram-Id": str(telegram_id)}
        claim = client.post("/api/v1/me/trial/claim", headers=headers, json={})
        redeem = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": code},
        )

    assert claim.status_code == redeem.status_code == 403
    with SessionLocal() as session:
        promo = session.get(PromoCode, promo_id)
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        saved_claim = session.scalar(select(TrialClaim).where(TrialClaim.user_id == user.id))
        assert promo is not None and promo.redemptions_count == 0
        assert saved_claim is not None and saved_claim.state == "AVAILABLE"


def test_first_enabled_start_creates_one_offer_and_old_user_keeps_promo_entry(monkeypatch):
    telegram_id = 991102
    old_telegram_id = 991103
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    with TestClient(app) as client:
        first = client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "New user"},
        )
        second = client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "New user"},
        )
        assert first.status_code == second.status_code == 200
        _accept_current_consents(telegram_id)
        offered = client.get("/api/v1/me/trial", headers={"X-Telegram-Id": str(telegram_id)})

        with SessionLocal() as session:
            session.add(
                User(
                    telegram_id=old_telegram_id,
                    display_name="Existing user",
                    first_bot_started_at=now_utc() - timedelta(days=10),
                )
            )
            session.commit()
        _accept_current_consents(old_telegram_id)
        old_status = client.get(
            "/api/v1/me/trial",
            headers={"X-Telegram-Id": str(old_telegram_id)},
        )

    assert {key: offered.json()[key] for key in ("state", "offer_available", "can_claim")} == {
        "state": "AVAILABLE",
        "offer_available": True,
        "can_claim": True,
    }
    assert {key: old_status.json()[key] for key in ("state", "offer_available", "can_claim")} == {
        "state": "NONE",
        "offer_available": False,
        "can_claim": True,
    }
    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        assert session.scalar(
            select(func.count(TrialClaim.id)).where(TrialClaim.user_id == user.id)
        ) == 1


def test_dismissed_welcome_offer_can_redeem_the_two_month_trial_promo(monkeypatch):
    """The barter promo must not be consumed by choosing "later" in the bot."""

    telegram_id = 991118
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(
        services,
        "_post_trial_fulfillment",
        lambda _url, *, payload, **_kwargs: _active_response(payload),
    )

    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Promo after later"},
        )
        code = "DEMO-TEST-PROMO-60D"
        with SessionLocal() as session:
            session.add(PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Example two-month campaign",
                trial_days=60,
                device_limit=2,
                max_redemptions=10,
            ))
            session.commit()
        _accept_current_consents(telegram_id)
        headers = {"X-Telegram-Id": str(telegram_id)}
        dismissed = client.post("/api/v1/me/trial/dismiss", headers=headers)
        redeemed = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": code},
        )

    assert dismissed.status_code == 200
    assert redeemed.status_code == 200
    assert redeemed.json()["source"] == "PROMO"
    assert redeemed.json()["duration_hours"] == 60 * 24
    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        claims = session.scalars(
            select(TrialClaim).where(TrialClaim.user_id == user.id)
        ).all()
        by_source = {claim.source: claim for claim in claims}
        assert by_source["ONBOARDING"].state == "AVAILABLE"
        assert by_source["PROMO"].state == "ACTIVE"
        assert by_source["PROMO"].duration_hours == 60 * 24


def test_live_trial_status_hides_offer_from_existing_panel_user(monkeypatch):
    telegram_id = 991180
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(main.settings, "remnawave_mode", "read_only")

    class ExistingUserGateway:
        def __init__(self, _settings) -> None:
            pass

        def get_users_by_telegram_id(self, requested_id: int) -> list[dict]:
            assert requested_id == telegram_id
            return [{"uuid": str(uuid4()), "telegramId": telegram_id}]

    monkeypatch.setattr(main, "HttpRemnawaveGateway", ExistingUserGateway)
    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Paid panel user"},
        )
        _accept_current_consents(telegram_id)
        response = client.get(
            "/api/v1/me/trial",
            headers={"X-Telegram-Id": str(telegram_id)},
        )

    assert response.status_code == 200
    assert response.json()["state"] == "AVAILABLE"
    assert response.json()["offer_available"] is False
    assert response.json()["can_claim"] is False
    assert response.json()["reason"] == "ACTIVE_SUBSCRIPTION"


def test_live_trial_status_allows_only_promo_for_expired_checkout_user(monkeypatch):
    telegram_id = 991183
    code = "EXPIRED-CHECKOUT"
    commercial_squad = str(uuid4())
    remote_uuid = str(uuid4())
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(main.settings, "remnawave_mode", "read_only")
    monkeypatch.setattr(
        main.settings,
        "remnawave_commercial_squad_uuids",
        commercial_squad,
    )

    class ExpiredCheckoutGateway:
        def __init__(self, _settings) -> None:
            pass

        def get_users_by_telegram_id(self, requested_id: int) -> list[dict]:
            assert requested_id == telegram_id
            return [
                {
                    "uuid": remote_uuid,
                    "username": f"tg_{telegram_id}",
                    "subscriptionUrl": f"https://sub.example/{remote_uuid}",
                    "telegramId": telegram_id,
                    "status": "EXPIRED",
                    "expireAt": (now_utc() - timedelta(minutes=1)).isoformat(),
                    "tag": "RES_CONNECT",
                    "description": "res-connect-checkout:" + "a" * 64,
                    "activeInternalSquads": [{"uuid": commercial_squad}],
                }
            ]

    monkeypatch.setattr(main, "HttpRemnawaveGateway", ExpiredCheckoutGateway)
    monkeypatch.setattr(
        services,
        "_post_trial_fulfillment",
        lambda _url, *, payload, **_kwargs: _active_response(payload),
    )
    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Expired checkout"},
        )
        _accept_current_consents(telegram_id)
        with SessionLocal() as session:
            promo = PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Expired checkout",
                trial_days=3,
                device_limit=2,
                max_redemptions=1,
            )
            session.add(promo)
            session.commit()

        headers = {"X-Telegram-Id": str(telegram_id)}
        status = client.get("/api/v1/me/trial", headers=headers)
        onboarding = client.post("/api/v1/me/trial/claim", headers=headers, json={})
        redeemed = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": code},
        )

    assert status.status_code == 200
    assert status.json()["state"] == "AVAILABLE"
    assert status.json()["can_claim"] is True
    assert status.json()["offer_available"] is False
    assert status.json()["reason"] is None
    assert onboarding.status_code == 409
    assert redeemed.status_code == 200
    assert redeemed.json()["state"] == "ACTIVE"
    assert redeemed.json()["source"] == "PROMO"


def test_expired_remote_must_still_be_exactly_checkout_owned(monkeypatch):
    commercial_squad = str(uuid4())
    telegram_id = 991184
    checked_at = now_utc()
    monkeypatch.setattr(
        main.settings,
        "remnawave_commercial_squad_uuids",
        commercial_squad,
    )
    valid = {
        "uuid": str(uuid4()),
        "username": f"tg_{telegram_id}",
        "subscriptionUrl": "https://sub.example/expired-checkout",
        "telegramId": telegram_id,
        "status": "DISABLED",
        "expireAt": (checked_at - timedelta(seconds=1)).isoformat(),
        "tag": "RES_CONNECT",
        "description": "res-connect-entitlements:" + "b" * 64,
        "activeInternalSquads": [commercial_squad],
    }

    assert main._is_demonstrably_expired_checkout_user(
        valid,
        telegram_id=telegram_id,
        checked_at=checked_at,
    )
    rejected = [
        {**valid, "status": "ACTIVE"},
        {**valid, "expireAt": (checked_at + timedelta(seconds=1)).isoformat()},
        {**valid, "description": "res-connect-trial:" + "b" * 64},
        {**valid, "description": "Managed by RES Connect"},
        {**valid, "tag": "OLD_USERS"},
        {**valid, "activeInternalSquads": [commercial_squad, str(uuid4())]},
        {
            **valid,
            "activeInternalSquads": [
                {"uuid": commercial_squad, "name": "old-users"}
            ],
        },
        {**valid, "activeInternalSquads": [{"name": "protected"}]},
    ]
    assert all(
        not main._is_demonstrably_expired_checkout_user(
            remote,
            telegram_id=telegram_id,
            checked_at=checked_at,
        )
        for remote in rejected
    )


def test_live_trial_status_fails_closed_when_panel_eligibility_is_unavailable(
    monkeypatch,
):
    telegram_id = 991181
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(main.settings, "remnawave_mode", "production")

    class UnavailableGateway:
        def __init__(self, _settings) -> None:
            pass

        def get_users_by_telegram_id(self, _telegram_id: int) -> list[dict]:
            raise RuntimeError("credentials unavailable")

    monkeypatch.setattr(main, "HttpRemnawaveGateway", UnavailableGateway)
    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Panel unavailable"},
        )
        _accept_current_consents(telegram_id)
        response = client.get(
            "/api/v1/me/trial",
            headers={"X-Telegram-Id": str(telegram_id)},
        )

    assert response.status_code == 200
    assert response.json()["offer_available"] is False
    assert response.json()["can_claim"] is False
    assert response.json()["reason"] == "ELIGIBILITY_UNAVAILABLE"


def test_live_trial_status_keeps_provisioning_retry_after_remote_create(monkeypatch):
    telegram_id = 991182
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(main.settings, "remnawave_mode", "read_only")

    class AmbiguousCreateGateway:
        def __init__(self, _settings) -> None:
            pass

        def get_users_by_telegram_id(self, requested_id: int) -> list[dict]:
            assert requested_id == telegram_id
            return [{"uuid": str(uuid4()), "telegramId": telegram_id}]

    monkeypatch.setattr(main, "HttpRemnawaveGateway", AmbiguousCreateGateway)
    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Retry trial"},
        )
        _accept_current_consents(telegram_id)
        with SessionLocal() as session:
            user = session.scalar(select(User).where(User.telegram_id == telegram_id))
            claim = session.scalar(select(TrialClaim).where(TrialClaim.user_id == user.id))
            assert claim is not None
            claim.state = "PROVISIONING"
            session.commit()
        response = client.get(
            "/api/v1/me/trial",
            headers={"X-Telegram-Id": str(telegram_id)},
        )

    assert response.status_code == 200
    assert response.json()["state"] == "PROVISIONING"
    assert response.json()["offer_available"] is True
    assert response.json()["can_claim"] is True
    assert response.json()["reason"] is None


def test_expired_active_trial_is_reported_as_used_without_access_url(monkeypatch):
    telegram_id = 991109
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    with TestClient(app) as client:
        with SessionLocal() as session:
            user = User(
                telegram_id=telegram_id,
                display_name="Expired trial",
                first_bot_started_at=now_utc() - timedelta(days=2),
            )
            session.add(user)
            session.flush()
            session.add(
                TrialClaim(
                    user_id=user.id,
                    telegram_id=telegram_id,
                    source="ONBOARDING",
                    state="ACTIVE",
                    duration_hours=24,
                    device_limit=2,
                    expires_at=now_utc() - timedelta(hours=1),
                    subscription_url="https://sub.example/expired",
                )
            )
            session.commit()
        _accept_current_consents(telegram_id)
        response = client.get(
            "/api/v1/me/trial",
            headers={"X-Telegram-Id": str(telegram_id)},
        )

    assert response.status_code == 200
    assert response.json()["state"] == "USED"
    assert response.json()["can_claim"] is False
    assert response.json()["reason"] == "ALREADY_CLAIMED"
    assert response.json()["subscription_url"] is None


def test_onboarding_claim_commits_before_cabinet_and_is_idempotent(monkeypatch):
    telegram_id = 991104
    calls: list[dict] = []
    monkeypatch.setattr(main.settings, "trials_enabled", True)

    def fulfill(
        _url: str,
        *,
        trial_fulfillment_secret: str,
        payload: dict,
        **_kwargs,
    ) -> httpx.Response:
        assert trial_fulfillment_secret == main.settings.trial_fulfillment_secret
        with SessionLocal() as observer:
            saved = observer.get(TrialClaim, payload["claim_id"])
            assert saved is not None and saved.state == "PROVISIONING"
        calls.append(payload)
        return _active_response(payload)

    monkeypatch.setattr(services, "_post_trial_fulfillment", fulfill)
    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Trial user"},
        )
        _accept_current_consents(telegram_id)
        headers = {"X-Telegram-Id": str(telegram_id)}
        activated = client.post("/api/v1/me/trial/claim", headers=headers, json={})
        replay = client.post("/api/v1/me/trial/claim", headers=headers, json={})
        status = client.get("/api/v1/me/trial", headers=headers)

    assert activated.status_code == replay.status_code == 200
    assert activated.json()["state"] == "ACTIVE"
    assert activated.json()["source"] == "ONBOARDING"
    assert activated.json()["subscription_url"].startswith("https://sub.example/")
    assert status.json()["state"] == "ACTIVE"
    assert len(calls) == 1
    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        notifications = session.scalars(
            select(NotificationOutbox).where(
                NotificationOutbox.user_id == user.id,
                NotificationOutbox.event_type == "trial.activated",
            )
        ).all()
        assert len(notifications) == 1
        assert notifications[0].body.endswith("(МСК).")


def test_promo_timeout_retries_same_claim_and_rejects_second_code(monkeypatch):
    telegram_id = 991105
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    first_code = "PROMO-ONE"
    second_code = "PROMO-TWO"
    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Promo user"},
        )
        _accept_current_consents(telegram_id)
        with SessionLocal() as session:
            session.add_all(
                [
                    PromoCode(
                        code_hash=promo_code_hash(first_code, main.settings.promo_code_secret),
                        label="First",
                        trial_days=2,
                        device_limit=3,
                        max_redemptions=5,
                    ),
                    PromoCode(
                        code_hash=promo_code_hash(second_code, main.settings.promo_code_secret),
                        label="Second",
                        trial_days=2,
                        device_limit=3,
                        max_redemptions=5,
                    ),
                ]
            )
            session.commit()

        monkeypatch.setattr(
            services,
            "_post_trial_fulfillment",
            lambda *_args, **_kwargs: httpx.Response(503, json={"detail": "busy"}),
        )
        headers = {"X-Telegram-Id": str(telegram_id)}
        timed_out = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": first_code},
        )
        status = client.get("/api/v1/me/trial", headers=headers)
        other = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": second_code},
        )
        monkeypatch.setattr(
            services,
            "_post_trial_fulfillment",
            lambda _url, *, payload, **_kwargs: _active_response(payload),
        )
        retried = client.post(
            "/api/v1/me/trial/redeem",
            headers=headers,
            json={"code": first_code.lower()},
        )

    assert timed_out.status_code == 503
    assert status.json()["state"] == "PROVISIONING"
    assert status.json()["can_claim"] is False
    assert other.status_code == 409
    assert retried.status_code == 200
    with SessionLocal() as session:
        promos = session.scalars(
            select(PromoCode).where(PromoCode.label.in_(["First", "Second"]))
        ).all()
        by_label = {promo.label: promo for promo in promos}
        assert by_label["First"].redemptions_count == 1
        assert by_label["Second"].redemptions_count == 0
        assert session.scalar(
            select(func.count(PromoRedemption.id)).where(
                PromoRedemption.promo_code_id == by_label["First"].id
            )
        ) == 1


def test_subscription_payload_classifies_owned_access_without_exposing_marker():
    base = {
        "uuid": "remote-user",
        "status": "ACTIVE",
        "subscriptionUrl": "https://sub.example/token",
    }
    trial = main.remnawave_subscription_payload(
        {**base, "description": "res-connect-trial:" + "a" * 64}
    )
    paid = main.remnawave_subscription_payload(
        {**base, "description": "res-connect-addon:" + "b" * 64}
    )
    entitlement_paid = main.remnawave_subscription_payload(
        {**base, "description": "res-connect-entitlements:" + "c" * 64}
    )
    manual = main.remnawave_subscription_payload(
        {**base, "description": "Managed by RES Connect"}
    )

    assert trial["access_type"] == "TRIAL"
    assert paid["access_type"] == "PAID"
    assert entitlement_paid["access_type"] == "PAID"
    assert manual["access_type"] == "MANUAL"
    assert trial["subscription_url"] == base["subscriptionUrl"]
    assert "description" not in trial | paid | entitlement_paid | manual


def test_subscription_payload_hides_disabled_trial_credential():
    payload = main.remnawave_subscription_payload(
        {
            "uuid": "provisional-trial",
            "status": "DISABLED",
            "description": "res-connect-trial:" + "a" * 64,
            "subscriptionUrl": "https://sub.example/must-not-leak",
        }
    )

    assert payload["access_type"] == "TRIAL"
    assert payload["status"] == "DISABLED"
    assert payload["subscription_url"] is None


def test_cabinet_conflict_releases_promo_capacity(monkeypatch):
    telegram_id = 991106
    code = "BLOCKED-PROMO"
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(
        services,
        "_post_trial_fulfillment",
        lambda *_args, **_kwargs: httpx.Response(409, json={"detail": "already used"}),
    )
    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Blocked promo"},
        )
        _accept_current_consents(telegram_id)
        with SessionLocal() as session:
            promo = PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Blocked",
                trial_days=1,
                device_limit=2,
                max_redemptions=1,
            )
            session.add(promo)
            session.commit()
            promo_id = promo.id
        response = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers={"X-Telegram-Id": str(telegram_id)},
            json={"code": code},
        )

    assert response.status_code == 409
    with SessionLocal() as session:
        promo = session.get(PromoCode, promo_id)
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        claim = session.scalar(
            select(TrialClaim).where(
                TrialClaim.user_id == user.id,
                TrialClaim.source == "PROMO",
            )
        )
        assert promo is not None and promo.redemptions_count == 0
        assert claim is not None and claim.state == "BLOCKED"
        assert session.scalar(
            select(func.count(PromoRedemption.id)).where(
                PromoRedemption.promo_code_id == promo_id
            )
        ) == 0


def test_paid_subscription_is_never_replaced_by_promo(monkeypatch):
    telegram_id = 991107
    code = "PAID-SAFE"
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    with TestClient(app) as client:
        with SessionLocal() as session:
            tariff = session.scalar(select(Tariff).where(Tariff.code == "plus"))
            user = User(telegram_id=telegram_id, display_name="Paid user")
            session.add(user)
            session.flush()
            subscription = Subscription(
                user_id=user.id,
                tariff_id=tariff.id,
                status=SubscriptionStatus.ACTIVE.value,
                expires_at=now_utc() + timedelta(days=30),
                device_limit=4,
            )
            promo = PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Paid safe",
                trial_days=1,
                device_limit=2,
                max_redemptions=1,
            )
            session.add_all([subscription, promo])
            session.commit()
            subscription_id = subscription.id
        _accept_current_consents(telegram_id)
        response = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers={"X-Telegram-Id": str(telegram_id)},
            json={"code": code},
        )

    assert response.status_code == 409
    with SessionLocal() as session:
        subscription = session.get(Subscription, subscription_id)
        assert subscription is not None
        assert subscription.status == SubscriptionStatus.ACTIVE.value
        assert subscription.device_limit == 4


def test_expired_paid_subscription_can_redeem_promo_without_replacing_history(
    monkeypatch,
):
    telegram_id = 991185
    code = "EXPIRED-LOCAL"
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(
        services,
        "_post_trial_fulfillment",
        lambda _url, *, payload, **_kwargs: _active_response(payload),
    )
    with TestClient(app) as client:
        with SessionLocal() as session:
            tariff = session.scalar(select(Tariff).where(Tariff.code == "plus"))
            user = User(
                telegram_id=telegram_id,
                display_name="Expired paid user",
                first_bot_started_at=now_utc() - timedelta(days=40),
            )
            session.add(user)
            session.flush()
            subscription = Subscription(
                user_id=user.id,
                tariff_id=tariff.id,
                # Production status synchronization can lag behind expiry.
                status=SubscriptionStatus.ACTIVE.value,
                starts_at=now_utc() - timedelta(days=31),
                expires_at=now_utc() - timedelta(days=1),
                device_limit=4,
            )
            promo = PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Expired local",
                trial_days=3,
                device_limit=2,
                max_redemptions=1,
            )
            session.add_all([subscription, promo])
            session.commit()
            subscription_id = subscription.id
        _accept_current_consents(telegram_id)
        response = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers={"X-Telegram-Id": str(telegram_id)},
            json={"code": code},
        )

    assert response.status_code == 200
    assert response.json()["source"] == "PROMO"
    with SessionLocal() as session:
        subscription = session.get(Subscription, subscription_id)
        assert subscription is not None
        assert subscription.status == SubscriptionStatus.ACTIVE.value
        assert subscription.device_limit == 4
        claim = session.scalar(
            select(TrialClaim).where(TrialClaim.user_id == subscription.user_id)
        )
        assert claim is not None and claim.state == "ACTIVE"


def test_expired_paid_history_hides_and_blocks_onboarding_offer(monkeypatch):
    telegram_id = 991186
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    with TestClient(app) as client:
        with SessionLocal() as session:
            tariff = session.scalar(select(Tariff).where(Tariff.code == "plus"))
            user = User(
                telegram_id=telegram_id,
                display_name="No second welcome trial",
                first_bot_started_at=now_utc() - timedelta(days=40),
            )
            session.add(user)
            session.flush()
            session.add_all(
                [
                    Subscription(
                        user_id=user.id,
                        tariff_id=tariff.id,
                        status=SubscriptionStatus.EXPIRED.value,
                        expires_at=now_utc() - timedelta(days=1),
                    ),
                    TrialClaim(
                        user_id=user.id,
                        telegram_id=telegram_id,
                        source="ONBOARDING",
                        state="AVAILABLE",
                        offered_at=now_utc() - timedelta(days=41),
                    ),
                ]
            )
            session.commit()
        _accept_current_consents(telegram_id)
        headers = {"X-Telegram-Id": str(telegram_id)}
        status = client.get("/api/v1/me/trial", headers=headers)
        claim = client.post("/api/v1/me/trial/claim", headers=headers, json={})

    assert status.status_code == 200
    assert status.json()["state"] == "AVAILABLE"
    assert status.json()["can_claim"] is True
    assert status.json()["offer_available"] is False
    assert claim.status_code == 409
    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.telegram_id == telegram_id))
        saved = session.scalar(select(TrialClaim).where(TrialClaim.user_id == user.id))
        assert saved is not None and saved.state == "AVAILABLE"


def test_expired_pending_suspended_unknown_and_trial_rows_fail_closed():
    statuses = [
        SubscriptionStatus.PENDING.value,
        SubscriptionStatus.SUSPENDED.value,
        "UNKNOWN",
        SubscriptionStatus.TRIAL.value,
    ]
    with TestClient(app):
        with SessionLocal() as session:
            tariff = session.scalar(select(Tariff).where(Tariff.code == "plus"))
            for offset, status in enumerate(statuses, start=1):
                user = User(
                    telegram_id=991190 + offset,
                    display_name=f"Ambiguous {status}",
                )
                session.add(user)
                session.flush()
                session.add(
                    Subscription(
                        user_id=user.id,
                        tariff_id=tariff.id,
                        status=status,
                        expires_at=now_utc() - timedelta(days=1),
                    )
                )
                session.flush()
                assert not services._has_only_expired_paid_subscriptions(
                    session,
                    user.id,
                )
                assert (
                    services._trial_block_reason(
                        session,
                        user,
                        allow_expired_paid=True,
                    )
                    == "ACTIVE_SUBSCRIPTION"
                )
            expired_paid = User(
                telegram_id=991195,
                display_name="Unambiguous paid history",
            )
            session.add(expired_paid)
            session.flush()
            session.add_all(
                [
                    Subscription(
                        user_id=expired_paid.id,
                        tariff_id=tariff.id,
                        status=status,
                        expires_at=now_utc() - timedelta(days=index + 1),
                    )
                    for index, status in enumerate(
                        (
                            SubscriptionStatus.ACTIVE.value,
                            SubscriptionStatus.EXPIRED.value,
                            SubscriptionStatus.CANCELED.value,
                        )
                    )
                ]
            )
            session.flush()
            assert services._has_only_expired_paid_subscriptions(
                session,
                expired_paid.id,
            )
            session.rollback()


def test_prior_trial_claim_still_blocks_promo_after_paid_expiry(monkeypatch):
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(
        services,
        "_post_trial_fulfillment",
        lambda _url, *, payload, **_kwargs: _active_response(payload),
    )
    with TestClient(app) as client:
        for offset, source in enumerate(("ONBOARDING", "PROMO")):
            telegram_id = 991200 + offset
            code = f"PRIOR-{source}"
            with SessionLocal() as session:
                tariff = session.scalar(select(Tariff).where(Tariff.code == "plus"))
                user = User(
                    telegram_id=telegram_id,
                    display_name=f"Prior {source}",
                    first_bot_started_at=now_utc() - timedelta(days=40),
                )
                promo = PromoCode(
                    code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                    label=f"Prior {source}",
                    trial_days=3,
                    device_limit=2,
                    max_redemptions=1,
                )
                session.add_all([user, promo])
                session.flush()
                session.add_all(
                    [
                        Subscription(
                            user_id=user.id,
                            tariff_id=tariff.id,
                            status=SubscriptionStatus.EXPIRED.value,
                            expires_at=now_utc() - timedelta(days=1),
                        ),
                        TrialClaim(
                            user_id=user.id,
                            telegram_id=telegram_id,
                            source=source,
                            state="HISTORICAL",
                            promo_code_id=promo.id if source == "PROMO" else None,
                            claimed_at=now_utc() - timedelta(days=10),
                            expires_at=now_utc() - timedelta(days=9),
                        ),
                    ]
                )
                session.commit()
                promo_id = promo.id
            _accept_current_consents(telegram_id)
            response = client.post(
                "/api/v1/me/promo-codes/redeem",
                headers={"X-Telegram-Id": str(telegram_id)},
                json={"code": code},
            )
            assert response.status_code == (200 if source == "ONBOARDING" else 409)
            with SessionLocal() as session:
                promo = session.get(PromoCode, promo_id)
                assert promo is not None and promo.redemptions_count == (
                    1 if source == "ONBOARDING" else 0
                )


def test_legacy_promo_redemption_without_claim_still_blocks_second_trial(
    monkeypatch,
):
    telegram_id = 991202
    code = "SECOND-PROMO"
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    with TestClient(app) as client:
        with SessionLocal() as session:
            tariff = session.scalar(select(Tariff).where(Tariff.code == "plus"))
            user = User(
                telegram_id=telegram_id,
                display_name="Legacy promo history",
                first_bot_started_at=now_utc() - timedelta(days=40),
            )
            prior_promo = PromoCode(
                code_hash=promo_code_hash(
                    "PRIOR-LEGACY-PROMO",
                    main.settings.promo_code_secret,
                ),
                label="Prior legacy promo",
                trial_days=3,
                device_limit=2,
                max_redemptions=10,
                redemptions_count=1,
            )
            next_promo = PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Second promo",
                trial_days=3,
                device_limit=2,
                max_redemptions=10,
            )
            session.add_all([user, prior_promo, next_promo])
            session.flush()
            session.add_all(
                [
                    Subscription(
                        user_id=user.id,
                        tariff_id=tariff.id,
                        status=SubscriptionStatus.EXPIRED.value,
                        expires_at=now_utc() - timedelta(days=1),
                    ),
                    PromoRedemption(
                        promo_code_id=prior_promo.id,
                        user_id=user.id,
                    ),
                ]
            )
            session.commit()
            next_promo_id = next_promo.id
        _accept_current_consents(telegram_id)
        status = client.get(
            "/api/v1/me/trial",
            headers={"X-Telegram-Id": str(telegram_id)},
        )
        response = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers={"X-Telegram-Id": str(telegram_id)},
            json={"code": code},
        )

    assert status.status_code == 200
    assert status.json()["can_claim"] is True
    assert status.json()["reason"] is None
    assert response.status_code == 409
    with SessionLocal() as session:
        next_promo = session.get(PromoCode, next_promo_id)
        assert next_promo is not None and next_promo.redemptions_count == 0


def test_expired_paid_subscription_with_local_mapping_stays_blocked(monkeypatch):
    telegram_id = 991187
    code = "MAPPED-EXPIRED"
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    with TestClient(app) as client:
        with SessionLocal() as session:
            tariff = session.scalar(select(Tariff).where(Tariff.code == "plus"))
            user = User(telegram_id=telegram_id, display_name="Mapped expired")
            promo = PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Mapped expired",
                trial_days=3,
                device_limit=2,
                max_redemptions=1,
            )
            session.add_all([user, promo])
            session.flush()
            session.add_all(
                [
                    Subscription(
                        user_id=user.id,
                        tariff_id=tariff.id,
                        status=SubscriptionStatus.EXPIRED.value,
                        expires_at=now_utc() - timedelta(days=1),
                    ),
                    RemnawaveUserMapping(
                        user_id=user.id,
                        remnawave_user_uuid=str(uuid4()),
                        remnawave_username=f"tg_{telegram_id}",
                        segment=UserSegment.COMMERCIAL.value,
                        management_mode="managed",
                    ),
                ]
            )
            session.commit()
            promo_id = promo.id
        _accept_current_consents(telegram_id)
        response = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers={"X-Telegram-Id": str(telegram_id)},
            json={"code": code},
        )

    assert response.status_code == 409
    with SessionLocal() as session:
        promo = session.get(PromoCode, promo_id)
        assert promo is not None and promo.redemptions_count == 0


def test_reserved_promo_retry_survives_campaign_shutdown_and_rate_limit(monkeypatch):
    telegram_id = 991112
    code = "RETRY-AFTER-503"
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(main.settings, "promo_redeem_max_attempts_per_15m", 1)
    monkeypatch.setattr(
        services,
        "_post_trial_fulfillment",
        lambda *_args, **_kwargs: httpx.Response(503, json={"detail": "busy"}),
    )

    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Retry promo"},
        )
        user = _accept_current_consents(telegram_id)
        with SessionLocal() as session:
            promo = PromoCode(
                code_hash=promo_code_hash(code, main.settings.promo_code_secret),
                label="Retry after shutdown",
                trial_days=3,
                device_limit=4,
                max_redemptions=1,
                expires_at=now_utc() + timedelta(hours=1),
            )
            session.add(promo)
            session.commit()
            promo_id = promo.id

        headers = {"X-Telegram-Id": str(telegram_id)}
        reserved = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": code},
        )
        assert reserved.status_code == 503

        with SessionLocal() as session:
            promo = session.get(PromoCode, promo_id)
            claim = session.scalar(
                select(TrialClaim).where(
                    TrialClaim.user_id == user.id,
                    TrialClaim.source == "PROMO",
                )
            )
            rate_limit = session.get(PromoRedeemRateLimit, user.id)
            assert promo is not None and claim is not None and rate_limit is not None
            assert promo.redemptions_count == 1
            assert claim.state == "PROVISIONING"
            assert (claim.duration_hours, claim.device_limit) == (72, 4)
            assert rate_limit.attempts == 1
            promo.is_active = False
            promo.expires_at = now_utc() - timedelta(seconds=1)
            promo.trial_days = 30
            promo.device_limit = 10
            session.commit()

        monkeypatch.setattr(
            services,
            "_post_trial_fulfillment",
            lambda _url, *, payload, **_kwargs: _active_response(payload),
        )
        retried = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": code.lower()},
        )

    assert retried.status_code == 200
    assert retried.json()["state"] == "ACTIVE"
    with SessionLocal() as session:
        promo = session.get(PromoCode, promo_id)
        claim = session.scalar(
            select(TrialClaim).where(
                TrialClaim.user_id == user.id,
                TrialClaim.source == "PROMO",
            )
        )
        rate_limit = session.get(PromoRedeemRateLimit, user.id)
        assert promo is not None and claim is not None and rate_limit is not None
        assert promo.redemptions_count == 1
        assert claim.state == "ACTIVE"
        assert (claim.duration_hours, claim.device_limit) == (72, 4)
        assert rate_limit.attempts == 1
        assert session.scalar(
            select(func.count(PromoRedemption.id)).where(
                PromoRedemption.promo_code_id == promo_id,
                PromoRedemption.user_id == user.id,
            )
        ) == 1


def test_promo_redeem_rate_limit_counts_malformed_and_invalid_codes(monkeypatch):
    telegram_id = 991110
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(main.settings, "promo_redeem_max_attempts_per_15m", 2)

    with TestClient(app) as client:
        client.post(
            "/api/v1/internal/bot-start",
            headers=BOT_SECRET,
            json={"telegram_id": telegram_id, "display_name": "Rate limited promo"},
        )
        user = _accept_current_consents(telegram_id)
        headers = {"X-Telegram-Id": str(telegram_id)}
        malformed = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": "!"},
        )
        invalid = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": "NO-SUCH-CODE"},
        )
        limited = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers=headers,
            json={"code": "ANOTHER-CODE"},
        )

    assert malformed.status_code == invalid.status_code == 400
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "900"
    with SessionLocal() as session:
        rate_limit = session.get(PromoRedeemRateLimit, user.id)
        assert rate_limit is not None
        assert rate_limit.attempts == 2


def test_promo_redeem_requires_auth_before_recording_an_attempt(monkeypatch):
    telegram_id = 991111
    monkeypatch.setattr(main.settings, "trials_enabled", True)
    monkeypatch.setattr(main.settings, "demo_mode", False)
    with SessionLocal() as session:
        user = User(telegram_id=telegram_id, display_name="No auth promo")
        session.add(user)
        session.commit()
        user_id = user.id

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/me/promo-codes/redeem",
            headers={"X-Telegram-Id": str(telegram_id)},
            json={"code": "NO-AUTH-CODE"},
        )

    assert response.status_code == 401
    with SessionLocal() as session:
        assert session.get(PromoRedeemRateLimit, user_id) is None


def test_promo_rate_limit_serializes_postgres_attempts_before_row_lock(monkeypatch):
    actions: list[tuple[str, object]] = []

    class FakeDialect:
        name = "postgresql"

    class FakeBind:
        dialect = FakeDialect()

    class FakeSession:
        bind = FakeBind()

        def execute(self, statement, parameters):
            actions.append(("advisory", (str(statement), parameters)))

        def scalar(self, statement):
            actions.append(("row", str(statement)))
            return PromoRedeemRateLimit(
                user_id="10000000-0000-4000-8000-000000000099",
                window_started_at=now_utc(),
                attempts=0,
                updated_at=now_utc(),
            )

        def commit(self):
            actions.append(("commit", None))

        def rollback(self):
            actions.append(("rollback", None))

    monkeypatch.setattr(services, "_exact_reserved_promo_retry", lambda *_args, **_kwargs: False)
    user = User(
        id="10000000-0000-4000-8000-000000000099",
        telegram_id=991199,
        display_name="Concurrent promo",
    )
    services.enforce_promo_redeem_rate_limit(
        FakeSession(),
        user,
        "VALID-CODE",
        promo_secret=main.settings.promo_code_secret,
        legacy_session_secret=main.settings.session_secret,
        max_attempts=10,
    )

    assert [action for action, _value in actions] == ["advisory", "row", "commit"]
    advisory_sql, parameters = actions[0][1]
    assert "pg_advisory_xact_lock" in advisory_sql
    assert isinstance(parameters["lock_key"], int)
    assert "FOR UPDATE" in actions[1][1]


def test_promo_rate_limit_fails_closed_when_attempt_store_is_unavailable(monkeypatch):
    class FakeDialect:
        name = "sqlite"

    class FakeBind:
        dialect = FakeDialect()

    class FailingSession:
        bind = FakeBind()

        def scalar(self, _statement):
            raise OperationalError("SELECT rate limit", {}, RuntimeError("offline"))

        def rollback(self):
            return None

    monkeypatch.setattr(services, "_exact_reserved_promo_retry", lambda *_args, **_kwargs: False)
    user = User(
        id="10000000-0000-4000-8000-000000000098",
        telegram_id=991198,
        display_name="Fail closed promo",
    )

    try:
        services.enforce_promo_redeem_rate_limit(
            FailingSession(),
            user,
            "VALID-CODE",
            promo_secret=main.settings.promo_code_secret,
            legacy_session_secret=main.settings.session_secret,
            max_attempts=10,
        )
    except services.TrialServiceError as error:
        assert error.status_code == 503
    else:
        raise AssertionError("Promo redemption must fail closed without its attempt store")
