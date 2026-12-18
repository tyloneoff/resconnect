"use client";

import Link from "next/link";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CreditCard,
  LockKeyhole,
  Minus,
  Plus,
  ShieldCheck,
  Smartphone,
} from "lucide-react";
import { FormEvent, useEffect, useMemo, useState } from "react";
import { Brand } from "./brand";
import { DEVICE_ADDONS_ENABLED } from "@/lib/public-config";
import { isPurchaseToken, purchaseStorage, storePurchaseSession } from "@/lib/purchase-session";
import { authenticateTelegramMiniApp } from "@/lib/telegram-session";

const plans = [
  { days: 3, label: "3 дня", price: 59, note: "Чтобы попробовать" },
  { days: 30, label: "30 дней", price: 239, note: "Оптимальный выбор" },
  { days: 90, label: "3 месяца", price: 679, note: "Выгоднее надолго" },
] as const;

const paymentMethods = [
  { value: "platega_2", label: "СБП", note: "По QR-коду" },
  { value: "platega_11", label: "Карта РФ", note: "Visa, Mastercard, Мир" },
  { value: "platega_13", label: "Криптовалюта", note: "Через платёжную страницу" },
] as const;

const MAX_EXTRA_DEVICES = 8;
const EXTRA_DEVICE_PRICE = 49;
const CREATE_TIMEOUT_MS = 15_000;

type PeriodDays = (typeof plans)[number]["days"];
type PaymentMethod = (typeof paymentMethods)[number]["value"];
type PurchaseResponse = {
  purchaseToken: string;
  paymentUrl: string;
};
type PurchaseMode = "subscription" | "device";

const PAYMENT_RECONCILIATION_DETAILS = new Set([
  "Payment creation is still being reconciled. Do not retry the payment.",
  "У вас уже есть незавершённая оплата подписки. Не создавайте новый платёж; дождитесь результата или обратитесь в поддержку.",
  "У вас уже есть незавершённая доплата за устройства. Дождитесь её результата или обновите страницу оплаты.",
]);
const PAYMENT_RECONCILIATION_MESSAGE =
  "Статус платежа уточняется. Не создавайте повторную оплату. Сохраните номер обращения, если он уже показан, или обратитесь в поддержку.";

export function ResConnectCheckout() {
  const [purchaseMode, setPurchaseMode] = useState<PurchaseMode>("subscription");
  const [periodDays, setPeriodDays] = useState<PeriodDays>(30);
  const [extraDevices, setExtraDevices] = useState(0);
  const [additionalDevices, setAdditionalDevices] = useState(1);
  const [checkoutToken, setCheckoutToken] = useState<string | null>(null);
  const [authState, setAuthState] = useState<"loading" | "ready" | "telegram_required" | "consent_required" | "manual_subscription" | "error">("loading");
  const [paymentMethod, setPaymentMethod] = useState<PaymentMethod>("platega_2");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedPlan = useMemo(
    () => plans.find((plan) => plan.days === periodDays) ?? plans[1],
    [periodDays],
  );
  const isDeviceAddon = DEVICE_ADDONS_ENABLED && purchaseMode === "device";
  const total = isDeviceAddon
    ? additionalDevices * EXTRA_DEVICE_PRICE
    : selectedPlan.price + extraDevices * EXTRA_DEVICE_PRICE;
  const totalDevices = 2 + extraDevices;

  useEffect(() => {
    const product = new URLSearchParams(window.location.search).get("product");
    setPurchaseMode(DEVICE_ADDONS_ENABLED && product === "device" ? "device" : "subscription");
  }, []);

  useEffect(() => {
    let active = true;
    void authenticateTelegramMiniApp()
      .then((session) => {
        if (!active) return;
        if (!session.checkoutAuthorized || !session.checkoutToken) {
          setAuthState(
            session.checkoutBlockReason === "manual_subscription"
              ? "manual_subscription"
              : "consent_required",
          );
          return;
        }
        setCheckoutToken(session.checkoutToken);
        setAuthState("ready");
      })
      .catch((reason: unknown) => {
        if (!active) return;
        setAuthState(reason instanceof Error && reason.message === "telegram_required" ? "telegram_required" : "error");
      });
    return () => { active = false; };
  }, []);

  async function submitPurchase(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSubmitting) {
      return;
    }

    if (!checkoutToken) {
      setError("Для оплаты сначала войдите в личный кабинет через Telegram.");
      return;
    }

    setIsSubmitting(true);
    setError(null);
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), CREATE_TIMEOUT_MS);

    try {
      const response = await fetch(
        isDeviceAddon
          ? "/cabinet/landing/res-connect/device-addons/purchase"
          : "/cabinet/landing/res-connect/purchase",
        {
          method: "POST",
          credentials: "same-origin",
          cache: "no-store",
          headers: {
            Accept: "application/json",
            "Content-Type": "application/json",
          },
          body: JSON.stringify(
            isDeviceAddon
              ? {
                  checkout_token: checkoutToken,
                  payment_method: paymentMethod,
                  additional_devices: additionalDevices,
                }
              : {
                  tariff_id: 1,
                  period_days: periodDays,
                  checkout_token: checkoutToken,
                  payment_method: paymentMethod,
                  is_gift: false,
                  extra_devices: extraDevices,
                  language: "ru",
                },
          ),
          signal: controller.signal,
        },
      );

      if (!response.ok) {
        if (response.status === 409 || response.status === 503) {
          const detail = await checkoutResponseDetail(response, "");
          if (PAYMENT_RECONCILIATION_DETAILS.has(detail)) {
            throw new PaymentReconciliationError(PAYMENT_RECONCILIATION_MESSAGE);
          }
          if (isDeviceAddon) {
            const message = response.status === 503
              ? "Проверка подписки временно недоступна. Попробуйте ещё раз позже."
              : "Увеличить лимит можно только для активной оплаченной подписки RES Connect.";
            throw new DeviceAddonRequestError(message, response.status);
          }
        }
        throw new Error(
          response.status === 429
            ? "rate_limit"
            : "purchase_failed",
        );
      }

      const purchase = parsePurchaseResponse(await response.json());
      try {
        storePurchaseSession(purchaseStorage(), purchase.purchaseToken);
      } catch {
        setError(
          "Не удалось сохранить данные возврата в этой вкладке. Разрешите временное хранилище сайта и попробуйте ещё раз.",
        );
        return;
      }

      window.location.assign(purchase.paymentUrl);
    } catch (requestError) {
      if (requestError instanceof DOMException && requestError.name === "AbortError") {
        setError(
          "Платёжная страница отвечает дольше обычного. Не повторяйте оплату сразу — сначала проверьте уведомления банка или напишите поддержке.",
        );
      } else if (requestError instanceof Error && requestError.message === "rate_limit") {
        setError("Слишком много попыток. Подождите несколько минут и повторите.");
      } else if (requestError instanceof PaymentReconciliationError) {
        setError(requestError.message);
      } else if (requestError instanceof DeviceAddonRequestError) {
        setError(requestError.message);
      } else {
        setError("Не удалось открыть оплату. Проверьте соединение и попробуйте позже.");
      }
    } finally {
      window.clearTimeout(timeout);
      setIsSubmitting(false);
    }
  }

  return (
    <div className="checkoutPage">
      <header className="checkoutHeader">
        <Link href="/" aria-label="RES Connect — на главную"><Brand /></Link>
        <span><LockKeyhole aria-hidden="true" /> Защищённая оплата</span>
      </header>

      <main className="checkoutMain">
        <section className="checkoutLead" aria-labelledby="checkout-title">
          <Link className="checkoutBack" href={isDeviceAddon ? "/cabinet" : "/#tariffs"}>
            <ArrowLeft aria-hidden="true" /> {isDeviceAddon ? "Назад в кабинет" : "Назад к тарифам"}
          </Link>
          <p className="checkoutEyebrow">RES Connect</p>
          <h1 id="checkout-title">{isDeviceAddon ? "Увеличить лимит устройств" : "Подключение без лишних шагов"}</h1>
          <p className="checkoutSubtitle">
            {isDeviceAddon
              ? "Добавьте места для новых устройств к действующей подписке. Срок её действия при этом не изменится."
              : "Выберите срок и способ оплаты. После подтверждения здесь появится ваша персональная ссылка."}
          </p>

          <div className="checkoutTrust" aria-label="Условия покупки">
            {isDeviceAddon ? <>
              <span><ShieldCheck aria-hidden="true" /><b>Срок не изменится</b><small>Покупка увеличивает только лимит устройств</small></span>
              <span><Smartphone aria-hidden="true" /><b>Для активной подписки</b><small>Доступно только для оплаченной RES Connect</small></span>
            </> : <>
              <span><ShieldCheck aria-hidden="true" /><b>Безопасный возврат</b><small>Секрет покупки остаётся только в этой вкладке</small></span>
              <span><Smartphone aria-hidden="true" /><b>2 устройства включены</b><small>Дополнительные — по 49 ₽</small></span>
            </>}
          </div>
        </section>

        <form className="checkoutForm" onSubmit={submitPurchase} noValidate>
          {!isDeviceAddon ? <fieldset className="checkoutFieldset">
            <legend><span>01</span><strong>Срок доступа</strong></legend>
            <div className="checkoutPlans">
              {plans.map((plan) => (
                <label className={periodDays === plan.days ? "isSelected" : ""} key={plan.days}>
                  <input
                    type="radio"
                    name="period"
                    value={plan.days}
                    checked={periodDays === plan.days}
                    onChange={() => setPeriodDays(plan.days)}
                  />
                  <span><b>{plan.label}</b><small>{plan.note}</small></span>
                  <strong>{plan.price} ₽</strong>
                  <Check aria-hidden="true" />
                </label>
              ))}
            </div>
          </fieldset> : null}

          <fieldset className="checkoutFieldset">
            <legend><span>{isDeviceAddon ? "01" : "02"}</span><strong>{isDeviceAddon ? "Дополнительные устройства" : "Устройства"}</strong></legend>
            <div className="deviceCounter">
              <div>
                <b>{isDeviceAddon ? additionalDevices : totalDevices} {deviceWord(isDeviceAddon ? additionalDevices : totalDevices)}</b>
                <small>{isDeviceAddon ? "От 1 до 8 за одну покупку, каждое +49 ₽" : "2 включены, каждое следующее +49 ₽"}</small>
              </div>
              <div className="counterControls">
                <button
                  type="button"
                  aria-label="Убрать дополнительное устройство"
                  disabled={isDeviceAddon ? additionalDevices === 1 : extraDevices === 0}
                  onClick={() => {
                    if (isDeviceAddon) {
                      setAdditionalDevices((value) => Math.max(1, value - 1));
                    } else {
                      setExtraDevices((value) => Math.max(0, value - 1));
                    }
                  }}
                ><Minus aria-hidden="true" /></button>
                <output aria-live="polite" aria-label={`${isDeviceAddon ? additionalDevices : totalDevices} устройств`}>
                  {isDeviceAddon ? additionalDevices : totalDevices}
                </output>
                <button
                  type="button"
                  aria-label="Добавить устройство"
                  disabled={isDeviceAddon ? additionalDevices === MAX_EXTRA_DEVICES : extraDevices === MAX_EXTRA_DEVICES}
                  onClick={() => {
                    if (isDeviceAddon) {
                      setAdditionalDevices((value) => Math.min(MAX_EXTRA_DEVICES, value + 1));
                    } else {
                      setExtraDevices((value) => Math.min(MAX_EXTRA_DEVICES, value + 1));
                    }
                  }}
                ><Plus aria-hidden="true" /></button>
              </div>
            </div>
            {isDeviceAddon ? (
              <p className="deviceAddonNote">
                Лимит увеличится после подтверждения оплаты. Дата окончания подписки останется прежней.
              </p>
            ) : null}
          </fieldset>

          <fieldset className="checkoutFieldset">
            <legend><span>{isDeviceAddon ? "02" : "03"}</span><strong>Telegram-авторизация</strong></legend>
            <p className="checkoutAuthState">{authState === "loading" ? "Проверяем Telegram…" : null}{authState === "ready" ? (isDeviceAddon ? "✓ Лимит будет увеличен у вашей активной подписки." : "✓ Покупка будет привязана к вашему Telegram ID.") : null}{authState === "telegram_required" ? "Войдите через Telegram, чтобы безопасно привязать покупку к вашему аккаунту." : null}{authState === "consent_required" ? "Сначала подтвердите соглашение и обработку данных в личном кабинете." : null}{authState === "manual_subscription" ? (isDeviceAddon ? "Увеличение лимита доступно только для активной оплаченной подписки RES Connect." : "Эта подписка выдана вручную и управляется в панели. Для изменения срока обратитесь в поддержку.") : null}{authState === "error" ? "Не удалось подтвердить Telegram. Откройте личный кабинет и повторите вход." : null}</p>
            {authState === "telegram_required" || authState === "consent_required" || authState === "error" ? (
              <Link className="checkoutAuthAction" href="/cabinet">
                {authState === "consent_required" ? "Подтвердить условия в кабинете" : "Войти через Telegram"}
                <ArrowRight aria-hidden="true" />
              </Link>
            ) : null}
          </fieldset>

          <fieldset className="checkoutFieldset">
            <legend><span>{isDeviceAddon ? "03" : "04"}</span><strong>Способ оплаты</strong></legend>
            <div className="paymentMethods">
              {paymentMethods.map((method) => (
                <label className={paymentMethod === method.value ? "isSelected" : ""} key={method.value}>
                  <input
                    type="radio"
                    name="payment-method"
                    value={method.value}
                    checked={paymentMethod === method.value}
                    onChange={() => setPaymentMethod(method.value)}
                  />
                  <CreditCard aria-hidden="true" />
                  <span><b>{method.label}</b><small>{method.note}</small></span>
                  <Check aria-hidden="true" />
                </label>
              ))}
            </div>
          </fieldset>

          <section className="checkoutTotal" aria-label="Итого">
            <div>
              {isDeviceAddon ? <>
                <span>Дополнительные устройства</span><b>{additionalDevices}</b>
                <span>Цена за устройство</span><b>{EXTRA_DEVICE_PRICE} ₽</b>
                <span>Срок подписки</span><b>Без изменений</b>
              </> : <>
                <span>Тариф</span><b>{selectedPlan.label}</b>
                <span>Устройства</span><b>{totalDevices}</b>
                {extraDevices > 0 ? <><span>Дополнительные устройства</span><b>{extraDevices * EXTRA_DEVICE_PRICE} ₽</b></> : null}
              </>}
            </div>
            <p><span>К оплате</span><strong>{total} ₽</strong></p>
          </section>

          {error ? <p className="checkoutError" role="alert">{error}</p> : null}

          <button className="checkoutSubmit" type="submit" disabled={isSubmitting || authState !== "ready"}>
            <LockKeyhole aria-hidden="true" />
            <span>{isSubmitting ? "Открываем оплату…" : `Перейти к оплате · ${total} ₽`}</span>
            <ArrowRight aria-hidden="true" />
          </button>

          <p className="checkoutCommission">Платёжный сервис может взимать комиссию. Итоговая сумма будет показана перед подтверждением оплаты.</p>
          <p className="checkoutLegal">Продолжая, вы принимаете <Link href="/legal/terms">условия сервиса</Link> и <Link href="/legal/privacy">политику конфиденциальности</Link>. Секрет покупки не добавляется в адрес страницы и не передаётся платёжному провайдеру.</p>
        </form>
      </main>
    </div>
  );
}

function parsePurchaseResponse(value: unknown): PurchaseResponse {
  if (typeof value !== "object" || value === null) {
    throw new Error("purchase_failed");
  }

  const response = value as { purchase_token?: unknown; payment_url?: unknown };
  if (!isPurchaseToken(response.purchase_token) || typeof response.payment_url !== "string") {
    throw new Error("purchase_failed");
  }

  const paymentUrl = new URL(response.payment_url);
  if (
    paymentUrl.protocol !== "https:" ||
    !paymentUrl.hostname ||
    paymentUrl.username ||
    paymentUrl.password
  ) {
    throw new Error("purchase_failed");
  }

  return { purchaseToken: response.purchase_token, paymentUrl: paymentUrl.toString() };
}

class DeviceAddonRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "DeviceAddonRequestError";
  }
}

class PaymentReconciliationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PaymentReconciliationError";
  }
}

async function checkoutResponseDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object" && typeof (body as { detail?: unknown }).detail === "string") {
      return (body as { detail: string }).detail;
    }
  } catch {}
  return fallback;
}

function deviceWord(value: number): string {
  const lastTwo = value % 100;
  const last = value % 10;
  if (lastTwo >= 11 && lastTwo <= 14) return "устройств";
  if (last === 1) return "устройство";
  if (last >= 2 && last <= 4) return "устройства";
  return "устройств";
}
