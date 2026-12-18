from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_help_routes_payment_and_connection_without_a_bot_detour() -> None:
    help_page = read("apps/web/app/help/page.tsx")

    assert 'href="/buy/res-connect"' in help_page
    assert 'href="/cabinet"' in help_page
    assert 'id="connection"' in help_page
    assert "BOT_URL" not in help_page
    assert "возвращаться в Telegram для покупки не нужно" in help_page


def test_checkout_has_an_authentication_recovery_action() -> None:
    checkout = read("apps/web/components/res-connect-checkout.tsx")

    assert 'className="checkoutAuthAction" href="/cabinet"' in checkout
    assert "Войти через Telegram" in checkout
    assert "Подтвердить условия в кабинете" in checkout


def test_bot_main_menu_exposes_the_same_origin_checkout() -> None:
    keyboard = read("src/fractal_remnawave_bot/keyboards.py")

    assert 'text="⚡ Купить или продлить"' in keyboard
    assert 'public_site_url(mini_app_url, "/buy/res-connect")' in keyboard
