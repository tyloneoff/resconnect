from sqlalchemy import select
from sqlalchemy.orm import Session

from res_connect_api.database import engine
from res_connect_api.gateways import MockRemnawaveGateway
from res_connect_api.models import PromoCode, RemnawaveUserMapping, Subscription, SubscriptionStatus, Tariff, User, UserSegment
from res_connect_api.services import promo_code_hash, provision_commercial_user, redeem_trial_promo


class RecordingGateway(MockRemnawaveGateway):
    create_calls = 0

    def create_user(self, payload: dict) -> dict:
        self.create_calls += 1
        user = {"uuid": "commercial-uuid", "subscriptionUrl": "https://sub.example/test", **payload}
        self.users = [user]
        return user


def test_commercial_provisioning_is_idempotent_and_assigns_squad():
    gateway = RecordingGateway([])
    with Session(engine) as session:
        user = User(telegram_id=778899, display_name="Test", segment=UserSegment.COMMERCIAL.value)
        session.add(user)
        session.commit()
        session.refresh(user)
        tariff = session.query(Tariff).filter_by(code="start").one()
        session.add(Subscription(user_id=user.id, tariff_id=tariff.id, status=SubscriptionStatus.ACTIVE.value, device_limit=2))
        session.commit()

        first = provision_commercial_user(session, user, gateway, ["squad-uuid"], 3, 2)
        second = provision_commercial_user(session, user, gateway, ["squad-uuid"], 3, 2)

        assert gateway.create_calls == 1
        assert first["activeInternalSquads"] == ["squad-uuid"]
        assert first["hwidDeviceLimit"] == 2
        assert first["telegramId"] == 778899
        assert first["tag"] == "RES_CONNECT"
        assert first["trafficLimitStrategy"] == "NO_RESET"
        assert second["uuid"] == first["uuid"]
        mapping = session.scalar(select(RemnawaveUserMapping).where(RemnawaveUserMapping.user_id == user.id))
        assert mapping is not None
        assert mapping.management_mode == "managed"


def test_provisioning_rejects_user_without_subscription():
    gateway = RecordingGateway([])
    with Session(engine) as session:
        user = User(telegram_id=778898, display_name="No access", segment=UserSegment.COMMERCIAL.value)
        session.add(user)
        session.commit()
        try:
            provision_commercial_user(session, user, gateway, ["squad-uuid"], 3, 2)
        except PermissionError as error:
            assert "subscription is required" in str(error)
        else:
            raise AssertionError("User without subscription was provisioned")


def test_trial_promo_is_single_use_and_creates_trial_subscription():
    with Session(engine) as session:
        user = User(telegram_id=778900, display_name="Promo Test", segment=UserSegment.COMMERCIAL.value)
        promo = PromoCode(code_hash=promo_code_hash("RES-TEST", "secret"), label="Test", trial_days=5, device_limit=1, max_redemptions=1)
        session.add_all([user, promo])
        session.commit()

        subscription = redeem_trial_promo(session, user, "res-test", "secret")

        assert subscription.status == SubscriptionStatus.TRIAL.value
        assert subscription.device_limit == 1
        try:
            redeem_trial_promo(session, user, "RES-TEST", "secret")
        except ValueError as error:
            assert "исчерпан" in str(error) or "использован" in str(error)
        else:
            raise AssertionError("Promo code was redeemed twice")
