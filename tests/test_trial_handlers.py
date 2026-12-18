from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fractal_remnawave_bot.config import Settings
from fractal_remnawave_bot.api_client import RESConnectAPIError
from fractal_remnawave_bot.handlers import build_router
from fractal_remnawave_bot.keyboards import Callback


class FakeMessage:
    def __init__(self, text: str = "/start") -> None:
        self.text = text
        self.from_user = SimpleNamespace(
            id=123456789,
            full_name="Trial User",
        )
        self.photo = None
        self.answers: list[tuple[str, dict]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append((text, kwargs))

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append((text, kwargs))


class FakeCallback:
    def __init__(self, data: str) -> None:
        self.data = data
        self.from_user = SimpleNamespace(
            id=123456789,
            full_name="Trial User",
        )
        self.message = FakeMessage()
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(
        self,
        text: str | None = None,
        *,
        show_alert: bool = False,
    ) -> None:
        self.answers.append((text, show_alert))


class FakeAPI:
    def __init__(self) -> None:
        self.auth_calls: list[tuple[int, str]] = []
        self.register_calls: list[tuple[int, str]] = []
        self.dismiss_calls: list[int] = []

    async def auth(self, telegram_id: int, display_name: str) -> dict:
        self.auth_calls.append((telegram_id, display_name))
        return {"access_token": "webauth-token"}

    async def register_bot_start(self, telegram_id: int, display_name: str) -> dict:
        self.register_calls.append((telegram_id, display_name))
        return {
            "access_token": "bot-start-token",
            "trial": {
                "state": "AVAILABLE",
                "source": "ONBOARDING",
                "offer_available": True,
                "can_claim": True,
                "expires_at": None,
            },
        }

    async def consents(self, _: int) -> dict:
        return {
            "required": {
                "terms": "terms-v1",
                "privacy": "privacy-v1",
                "personal_data": "personal-v1",
            },
            "missing": [],
            "complete": True,
        }

    async def accept_consent(self, _: int, __: str, ___: str) -> dict:
        return await self.consents(123456789)

    async def trial_status(self, _: int) -> dict:
        return {
            "state": "AVAILABLE",
            "source": "ONBOARDING",
            "offer_available": True,
            "can_claim": True,
            "expires_at": None,
        }

    async def claim_trial(self, _: int) -> dict:
        return {
            "state": "ACTIVE",
            "source": "ONBOARDING",
            "offer_available": False,
            "can_claim": False,
            "expires_at": "2026-08-12T12:30:00Z",
        }

    async def dismiss_trial(self, telegram_id: int) -> dict:
        self.dismiss_calls.append(telegram_id)
        return {
            "state": "AVAILABLE",
            "source": "ONBOARDING",
            "offer_available": False,
            "can_claim": True,
            "expires_at": None,
        }


def _settings() -> Settings:
    return Settings(
        bot_token="123456:token-for-test-only-abcdefghijklmnopqrstuvwxyz",
        service_name="RES Connect",
        mini_app_url="https://vpn.example.com/cabinet",
    )


def _handler(router, observer: str, name: str):
    handlers = getattr(router, observer).handlers
    return next(item.callback for item in handlers if item.callback.__name__ == name)


def test_normal_start_registers_bot_start_and_shows_trial_offer() -> None:
    api = FakeAPI()
    router = build_router(_settings(), api)
    message = FakeMessage()

    asyncio.run(_handler(router, "message", "start")(message))

    assert api.register_calls == [(123456789, "Trial User")]
    assert api.auth_calls == []
    assert "Попробуйте RES Connect бесплатно" in message.answers[0][0]
    callbacks = [
        button.callback_data
        for row in message.answers[0][1]["reply_markup"].inline_keyboard
        for button in row
    ]
    assert callbacks == [Callback.TRIAL_CLAIM, Callback.TRIAL_LATER]


def test_webauth_start_registers_first_bot_start_before_login_approval() -> None:
    api = FakeAPI()
    router = build_router(_settings(), api)
    message = FakeMessage(f"/start webauth_{'A' * 24}")

    asyncio.run(_handler(router, "message", "start")(message))

    assert api.auth_calls == []
    assert api.register_calls == [(123456789, "Trial User")]
    assert "Подтвердите вход" in message.answers[0][0]


def test_malformed_webauth_start_never_registers_trial_start() -> None:
    api = FakeAPI()
    router = build_router(_settings(), api)
    message = FakeMessage("/start webauth_bad")

    asyncio.run(_handler(router, "message", "start")(message))

    assert api.auth_calls == []
    assert api.register_calls == []
    assert "повреждена" in message.answers[0][0]


def test_completed_consent_transitions_to_trial_offer() -> None:
    api = FakeAPI()
    router = build_router(_settings(), api)
    callback = FakeCallback(Callback.ACCEPT_PERSONAL_DATA)

    asyncio.run(_handler(router, "callback_query", "accept_legal")(callback))

    assert "Попробуйте RES Connect бесплатно" in callback.message.edits[0][0]


def test_trial_claim_renders_exact_expiry_and_later_returns_to_welcome() -> None:
    api = FakeAPI()
    router = build_router(_settings(), api)
    claim = FakeCallback(Callback.TRIAL_CLAIM)
    later = FakeCallback(Callback.TRIAL_LATER)

    asyncio.run(_handler(router, "callback_query", "claim_trial")(claim))
    asyncio.run(_handler(router, "callback_query", "dismiss_trial")(later))

    assert "12.08.2026, 15:30 (МСК)" in claim.message.edits[0][0]
    assert api.dismiss_calls == [123456789]
    assert "RES Connect" in later.message.edits[0][0]
    callbacks = [
        button.callback_data
        for row in later.message.edits[0][1]["reply_markup"].inline_keyboard
        for button in row
        if button.callback_data
    ]
    assert Callback.TRIAL_CLAIM in callbacks


def test_permanent_trial_conflict_closes_offer_controls() -> None:
    class BlockedAPI(FakeAPI):
        async def claim_trial(self, _: int) -> dict:
            raise RESConnectAPIError("blocked", status_code=409)

    router = build_router(_settings(), BlockedAPI())
    callback = FakeCallback(Callback.TRIAL_CLAIM)

    asyncio.run(_handler(router, "callback_query", "claim_trial")(callback))

    assert callback.answers == [(None, False)]
    assert "Пробный период недоступен" in callback.message.edits[0][0]
    callbacks = [
        button.callback_data
        for row in callback.message.edits[0][1]["reply_markup"].inline_keyboard
        for button in row
        if button.callback_data
    ]
    assert Callback.TRIAL_CLAIM not in callbacks


def test_home_does_not_label_promo_only_or_old_user_as_onboarding_trial() -> None:
    class PromoOnlyAPI(FakeAPI):
        def __init__(self, trial: dict) -> None:
            super().__init__()
            self.trial = trial

        async def trial_status(self, _: int) -> dict:
            return self.trial

    for trial in (
        {
            "state": "NONE",
            "source": None,
            "offer_available": False,
            "can_claim": True,
        },
        {
            "state": "PROVISIONING",
            "source": "PROMO",
            "offer_available": False,
            "can_claim": True,
        },
    ):
        router = build_router(_settings(), PromoOnlyAPI(trial))
        callback = FakeCallback(Callback.HOME)

        asyncio.run(_handler(router, "callback_query", "home")(callback))

        callbacks = [
            button.callback_data
            for row in callback.message.edits[0][1]["reply_markup"].inline_keyboard
            for button in row
            if button.callback_data
        ]
        assert Callback.TRIAL_CLAIM not in callbacks
