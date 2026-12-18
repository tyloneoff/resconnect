from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

import res_connect_api.auth as auth
from res_connect_api.auth import (
    AuthenticationError,
    create_checkout_token,
    create_pkce_code_challenge,
    create_session_token,
    decode_checkout_token,
    validate_telegram_oidc_id_token,
    verify_session_token,
)
from res_connect_api.config import Settings


def test_signed_session_round_trip():
    settings = Settings(session_secret="x" * 48)
    token = create_session_token("user-123", settings)
    assert verify_session_token(token, settings) == "user-123"


def test_tampered_session_is_rejected():
    settings = Settings(session_secret="x" * 48)
    token = create_session_token("user-123", settings)
    try:
        verify_session_token(token + "broken", settings)
    except AuthenticationError:
        pass
    else:
        raise AssertionError("Tampered token must be rejected")


def test_checkout_token_round_trip_binds_user_and_session_version():
    settings = Settings(checkout_auth_secret="c" * 64)
    token = create_checkout_token(
        123456789,
        settings,
        user_id="11111111-1111-4111-8111-111111111111",
        session_version=7,
    )

    claims = decode_checkout_token(token, settings)

    assert claims["sub"] == "11111111-1111-4111-8111-111111111111"
    assert claims["tg"] == 123456789
    assert claims["ver"] == 7


def test_pkce_code_challenge_matches_rfc_7636_vector():
    assert create_pkce_code_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == (
        "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )


def _oidc_claims(*, nonce: str = "expected-nonce") -> dict:
    now = datetime.now(UTC)
    return {
        "iss": auth.TELEGRAM_OIDC_ISSUER,
        "aud": "oidc-test-client",
        "sub": "123456789",
        "id": 123456789,
        "nonce": nonce,
        "iat": now,
        "exp": now + timedelta(minutes=5),
    }


def _stub_telegram_jwks(monkeypatch, public_key) -> None:
    signing_key = SimpleNamespace(key=public_key)
    monkeypatch.setattr(
        auth,
        "telegram_oidc_jwks_client",
        lambda: SimpleNamespace(get_signing_key_from_jwt=lambda _token: signing_key),
    )


def test_telegram_oidc_id_token_validates_signed_rs256_token(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _stub_telegram_jwks(monkeypatch, private_key.public_key())
    token = jwt.encode(_oidc_claims(), private_key, algorithm="RS256")

    claims = validate_telegram_oidc_id_token(
        token,
        Settings(telegram_oidc_client_id="oidc-test-client"),
        expected_nonce="expected-nonce",
    )
    assert claims["sub"] == "123456789"


@pytest.mark.parametrize(
    "invalid_case",
    ["issuer", "audience", "expired", "missing-subject", "nonce", "hs256"],
)
def test_telegram_oidc_id_token_rejects_invalid_claims_or_algorithm(monkeypatch, invalid_case):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _stub_telegram_jwks(monkeypatch, private_key.public_key())
    claims = _oidc_claims()
    algorithm = "RS256"
    signing_key = private_key
    expected_nonce = "expected-nonce"
    if invalid_case == "issuer":
        claims["iss"] = "https://attacker.example"
    elif invalid_case == "audience":
        claims["aud"] = "other-client"
    elif invalid_case == "expired":
        claims["exp"] = datetime.now(UTC) - timedelta(minutes=5)
    elif invalid_case == "missing-subject":
        claims.pop("sub")
    elif invalid_case == "nonce":
        claims["nonce"] = "different-nonce"
    elif invalid_case == "hs256":
        algorithm = "HS256"
        signing_key = "attacker-controlled-secret-with-32-bytes"
    token = jwt.encode(claims, signing_key, algorithm=algorithm)

    with pytest.raises(AuthenticationError):
        validate_telegram_oidc_id_token(
            token,
            Settings(telegram_oidc_client_id="oidc-test-client"),
            expected_nonce=expected_nonce,
        )


def test_production_rejects_demo_configuration():
    settings = Settings(app_env="production", demo_mode=True)
    try:
        settings.validate_runtime()
    except ValueError as error:
        assert "DEMO_MODE" in str(error)
    else:
        raise AssertionError("Unsafe production configuration must fail")


def test_production_rejects_writes_outside_production_remnawave_mode():
    settings = Settings(
        app_env="production",
        demo_mode=False,
            admin_secret="a" * 32,
            session_secret="s" * 48,
            checkout_auth_secret="c" * 64,
            bot_token="test-bot-token",
        bot_service_secret="b" * 32,
        remnawave_mode="read_only",
        remnawave_write_enabled=True,
        commercial_provisioning_enabled=True,
        remnawave_commercial_squad_uuids="77777777-7777-4777-8777-777777777777",
    )
    try:
        settings.validate_runtime()
    except ValueError as error:
        assert "REMNAWAVE_MODE must be production" in str(error)
    else:
        raise AssertionError("Writes outside production Remnawave mode must fail")


def test_production_accepts_explicit_provisioning_configuration():
    settings = Settings(
        app_env="production",
        demo_mode=False,
        admin_secret="a" * 32,
        session_secret="s" * 48,
        checkout_auth_secret="c" * 64,
        bot_token="test-bot-token",
        bot_service_secret="b" * 32,
        payment_event_secret="e" * 64,
        remnawave_mode="production",
        remnawave_write_enabled=True,
        commercial_provisioning_enabled=True,
        remnawave_commercial_squad_uuids="77777777-7777-4777-8777-777777777777",
        remnawave_base_url="https://panel.example.com",
        remnawave_token="scoped-token",
    )
    settings.validate_runtime()


def test_production_trials_require_internal_sink_and_separate_secret():
    common = {
        "app_env": "production",
        "demo_mode": False,
        "admin_secret": "a" * 32,
        "session_secret": "s" * 48,
        "checkout_auth_secret": "c" * 64,
        "bot_token": "test-bot-token",
        "bot_service_secret": "b" * 32,
        "payment_event_secret": "e" * 64,
        "remnawave_mode": "production",
        "remnawave_base_url": "https://panel.example.com",
        "remnawave_token": "scoped-token",
        "trials_enabled": True,
        "trial_fulfillment_secret": "f" * 64,
        "promo_code_secret": "p" * 64,
    }
    Settings(**common).validate_runtime()

    with pytest.raises(ValueError, match="TRIAL_FULFILLMENT_URL"):
        Settings(
            **{
                **common,
                "trial_fulfillment_url": "https://attacker.example/internal/trials",
            }
        ).validate_runtime()
    with pytest.raises(ValueError, match="TRIAL_FULFILLMENT_SECRET"):
        Settings(**{**common, "trial_fulfillment_secret": "short"}).validate_runtime()
    with pytest.raises(ValueError, match="TRIAL_FULFILLMENT_SECRET"):
        Settings(
            **{
                **common,
                "trial_fulfillment_secret": common["checkout_auth_secret"],
            }
        ).validate_runtime()
    with pytest.raises(ValueError, match="PROMO_CODE_SECRET"):
        Settings(**{**common, "promo_code_secret": "s" * 48}).validate_runtime()
    with pytest.raises(ValueError, match="TRIAL_FULFILLMENT_TIMEOUT_SECONDS"):
        Settings(**{**common, "trial_fulfillment_timeout_seconds": 31}).validate_runtime()
    with pytest.raises(ValueError, match="PROMO_REDEEM_MAX_ATTEMPTS_PER_15M"):
        Settings(
            **{**common, "promo_redeem_max_attempts_per_15m": 0}
        ).validate_runtime()


def test_production_manual_linking_requires_an_admin_allowlist():
    settings = Settings(
        app_env="production",
        demo_mode=False,
        admin_secret="a" * 32,
        session_secret="s" * 48,
        checkout_auth_secret="c" * 64,
        bot_token="test-bot-token",
        bot_service_secret="b" * 32,
        payment_event_secret="e" * 64,
        remnawave_mode="production",
        manual_link_write_enabled=True,
        remnawave_base_url="https://panel.example.com",
        remnawave_token="scoped-token",
    )
    try:
        settings.validate_runtime()
    except ValueError as error:
        assert "MANUAL_LINK_ADMIN_TELEGRAM_IDS" in str(error)
    else:
        raise AssertionError("Manual links without an admin allowlist must fail")
