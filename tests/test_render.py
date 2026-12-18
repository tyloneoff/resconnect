from datetime import UTC, datetime
import unittest

from fractal_remnawave_bot.domain import SubscriptionProfile, SubscriptionStatus
from fractal_remnawave_bot.render import (
    format_bytes,
    render_cabinet,
    render_not_linked,
    render_renew_notice,
    render_trial_activated,
    render_trial_offer,
)


class RenderTest(unittest.TestCase):
    def test_format_bytes_uses_human_units(self):
        self.assertEqual(format_bytes(10_737_418_240), "10 ГБ")
        self.assertEqual(format_bytes(None), "безлимит")

    def test_render_cabinet_contains_subscription_without_payment_flow(self):
        profile = SubscriptionProfile(
            telegram_id=1794884474,
            name="Данил",
            username="fractal_user",
            short_uuid="abc12345",
            subscription_url="https://subs.example.com/sub/abc12345",
            status=SubscriptionStatus.ACTIVE,
            plan_name="Пробник Fractal",
            used_bytes=0,
            traffic_limit_bytes=10_737_418_240,
            connected_devices=0,
            device_limit=5,
            expires_at=datetime(2026, 6, 22, 9, 3, tzinfo=UTC),
        )

        text = render_cabinet(profile)

        self.assertIn("https://subs.example.com/sub/abc12345", text)
        self.assertIn("Пробник Fractal", text)
        self.assertNotIn("оплат", text.lower())
        self.assertIn("панели", text)

    def test_render_not_linked_contains_telegram_id(self):
        text = render_not_linked(1794884474)

        self.assertIn("1794884474", text)
        self.assertIn("не привязан", text)

    def test_trial_offer_explains_duration_and_one_time_limit(self):
        text = render_trial_offer()

        self.assertIn("1 день", text)
        self.assertIn("24 часов", text)
        self.assertIn("один раз", text)

    def test_trial_activation_uses_exact_moscow_expiry_time(self):
        text = render_trial_activated({
            "state": "ACTIVE",
            "expires_at": "2026-08-12T12:30:00Z",
        })

        self.assertIn("12.08.2026, 15:30 (МСК)", text)

    def test_renewal_routes_to_live_site_payment(self):
        text = render_renew_notice("https://t.me/example_support_bot")

        self.assertIn("оплатите подписку на сайте", text)
        self.assertIn("обновится автоматически", text)
        self.assertNotIn("готовится к запуску", text)


if __name__ == "__main__":
    unittest.main()
