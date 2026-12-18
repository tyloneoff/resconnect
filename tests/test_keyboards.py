from fractal_remnawave_bot.keyboards import (
    Callback,
    main_menu,
    notification_menu,
    renew_menu,
    trial_offer_menu,
)


MINI_APP_URL = "https://vpn.example.com/cabinet/"
DEFAULT_SUPPORT_URL = "https://t.me/example_support_bot"
OVERRIDE_SUPPORT_URL = "https://t.me/custom_support_bot"


def _button_urls(markup):
    return [
        button.web_app.url if button.web_app is not None else button.url
        for row in markup.inline_keyboard
        for button in row
    ]


def _button_callbacks(markup):
    return [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data is not None
    ]


def test_trial_offer_has_explicit_claim_and_later_actions():
    assert _button_callbacks(trial_offer_menu()) == [
        Callback.TRIAL_CLAIM,
        Callback.TRIAL_LATER,
    ]


def test_main_menu_can_restore_a_dismissed_trial_action():
    callbacks = _button_callbacks(main_menu(MINI_APP_URL, trial_available=True))

    assert callbacks.count(Callback.TRIAL_CLAIM) == 1
    assert Callback.TRIAL_CLAIM not in _button_callbacks(main_menu(MINI_APP_URL))


def test_root_relative_urls_do_not_inherit_the_mini_app_path():
    urls = _button_urls(main_menu(MINI_APP_URL))

    assert "https://vpn.example.com/help" in urls
    assert "https://vpn.example.com/buy/res-connect" in urls
    assert "https://vpn.example.com/cabinet/help" not in urls
    assert "https://vpn.example.com/cabinet/buy/res-connect" not in urls


def test_renewal_menu_uses_the_root_checkout_route():
    urls = _button_urls(renew_menu(None, MINI_APP_URL))

    assert "https://vpn.example.com/buy/res-connect" in urls
    assert "https://vpn.example.com/cabinet/buy/res-connect" not in urls


def test_notification_routes_do_not_duplicate_the_cabinet_segment():
    expiring_urls = _button_urls(notification_menu("subscription.expiring", MINI_APP_URL, None))
    paid_urls = _button_urls(notification_menu("payment.confirmed", MINI_APP_URL, None))
    addon_urls = _button_urls(
        notification_menu("payment.device_addon.confirmed", MINI_APP_URL, None)
    )
    trial_urls = _button_urls(notification_menu("trial.activated", MINI_APP_URL, None))

    assert "https://vpn.example.com/buy/res-connect" in expiring_urls
    assert "https://vpn.example.com/cabinet" in paid_urls
    assert "https://vpn.example.com/cabinet" in addon_urls
    assert "https://vpn.example.com/cabinet" in trial_urls
    assert "https://vpn.example.com/cabinet/cabinet" not in paid_urls
    assert "https://vpn.example.com/cabinet/cabinet" not in addon_urls
    assert "https://vpn.example.com/cabinet/cabinet" not in trial_urls


def test_support_buttons_use_the_official_support_bot_by_default():
    assert DEFAULT_SUPPORT_URL in _button_urls(main_menu(MINI_APP_URL))
    assert DEFAULT_SUPPORT_URL in _button_urls(renew_menu(None, MINI_APP_URL))
    assert DEFAULT_SUPPORT_URL in _button_urls(
        notification_menu("payment.confirmed", MINI_APP_URL, None)
    )


def test_support_buttons_honor_an_explicit_support_url_override():
    assert OVERRIDE_SUPPORT_URL in _button_urls(
        main_menu(MINI_APP_URL, OVERRIDE_SUPPORT_URL)
    )
    assert OVERRIDE_SUPPORT_URL in _button_urls(
        renew_menu(OVERRIDE_SUPPORT_URL, MINI_APP_URL)
    )
    assert OVERRIDE_SUPPORT_URL in _button_urls(
        notification_menu("payment.confirmed", MINI_APP_URL, OVERRIDE_SUPPORT_URL)
    )
