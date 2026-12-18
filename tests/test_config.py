import unittest

from fractal_remnawave_bot.config import Settings


class SettingsTest(unittest.TestCase):
    def test_settings_can_load_mock_without_remnawave_credentials(self):
        settings = Settings.from_env(
            require_bot_token=False,
            env={
                "BOT_MOCK_MODE": "true",
                "SERVICE_NAME": "Fractal Test",
            },
        )

        self.assertTrue(settings.mock_mode)
        self.assertEqual(settings.service_name, "Fractal Test")

    def test_backend_mode_does_not_require_remnawave_credentials(self):
        settings = Settings.from_env(
            require_bot_token=False,
            env={"BOT_MOCK_MODE": "false"},
        )

        self.assertFalse(settings.mock_mode)

    def test_settings_parse_admin_telegram_ids(self):
        settings = Settings.from_env(
            require_bot_token=False,
            env={
                "BOT_MOCK_MODE": "true",
                "ADMIN_TELEGRAM_IDS": "123, 456",
            },
        )

        self.assertTrue(settings.is_admin(123))
        self.assertTrue(settings.is_admin(456))
        self.assertFalse(settings.is_admin(789))


if __name__ == "__main__":
    unittest.main()
