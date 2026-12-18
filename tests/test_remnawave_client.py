import unittest
from importlib.util import find_spec

from fractal_remnawave_bot.config import Settings
from fractal_remnawave_bot.domain import TelegramActor


if find_spec("httpx") is not None:
    from fractal_remnawave_bot.remnawave_client import HTTPRemnawaveGateway
else:
    HTTPRemnawaveGateway = object


class FakeGateway(HTTPRemnawaveGateway):
    async def _get(self, path):
        self.path = path
        return [
            {
                "uuid": "11111111-1111-4111-8111-111111111111",
                "shortUuid": "abc12345",
                "username": "example_user",
                "status": "active",
                "trafficLimitBytes": 10737418240,
                "expireAt": "2026-06-22T09:03:00Z",
                "subscriptionUrl": "https://sub.example.com/sub/abc12345",
                "hwidDeviceLimit": 5,
                "userTraffic": {
                    "usedTrafficBytes": 2147483648,
                },
            }
        ]


class RemnawaveClientTest(unittest.IsolatedAsyncioTestCase):
    @unittest.skipIf(find_spec("httpx") is None, "httpx is not installed")
    async def test_profile_uses_nested_user_traffic(self):
        settings = Settings.from_env(
            require_bot_token=False,
            env={
                "BOT_MOCK_MODE": "false",
                "REMNAWAVE_BASE_URL": "https://panel.example.com",
                "REMNAWAVE_TOKEN": "token",
                "SUBSCRIPTION_PUBLIC_BASE_URL": "https://sub.example.com",
            },
        )
        gateway = FakeGateway(settings)

        profile = await gateway.get_profile(TelegramActor(id=10001, full_name="Demo User"))

        self.assertEqual(gateway.path, "/users/by-telegram-id/10001")
        self.assertEqual(profile.name, "example_user")
        self.assertEqual(profile.used_bytes, 2147483648)
        self.assertEqual(profile.device_limit, 5)
        self.assertEqual(profile.subscription_url, "https://sub.example.com/sub/abc12345")


if __name__ == "__main__":
    unittest.main()
