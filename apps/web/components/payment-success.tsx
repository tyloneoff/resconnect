"use client";

import Link from "next/link";
import {
  ArrowRight,
  Check,
  CircleAlert,
  Clock3,
  Copy,
  ExternalLink,
  LoaderCircle,
  ShieldCheck,
} from "lucide-react";
import { useEffect, useState } from "react";
import { DEVICE_ADDONS_ENABLED } from "@/lib/public-config";
import { clearPurchaseSession, purchaseStorage, readPurchaseSession } from "@/lib/purchase-session";

const POLL_INTERVAL_MS = 2_500;
const RETRY_INTERVAL_MS = 5_000;
const STATUS_TIMEOUT_MS = 10_000;

type PublicStatus = "pending" | "paid" | "delivered" | "failed" | "expired";
type PurchaseKind = "DEVICE_ADDON" | null;
type ParsedPublicStatus = {
  status: PublicStatus;
  subscriptionUrl: string | null;
  supportReference: string | null;
  purchaseKind: PurchaseKind;
};

type ResultState =
  | { kind: "checking" }
  | { kind: "pending"; paid: boolean; temporarilyUnavailable: boolean; purchaseKind: PurchaseKind }
  | { kind: "delivered"; subscriptionUrl: string | null; purchaseKind: PurchaseKind }
  | { kind: "failed"; supportReference: string | null; purchaseKind: PurchaseKind }
  | { kind: "expired" }
  | { kind: "missing" }
  | { kind: "invalid_delivery" };

export function PaymentSuccess({ supportUrl }: { supportUrl: string }) {
  const [state, setState] = useState<ResultState>({ kind: "checking" });
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let active = true;
    let pollTimer: number | undefined;
    let requestController: AbortController | undefined;
    let consecutiveFailures = 0;

    let storage: Storage;
    try {
      storage = purchaseStorage();
    } catch {
      setState({ kind: "missing" });
      return;
    }

    const initialSession = readPurchaseSession(storage);
    if (!initialSession) {
      setState({ kind: "missing" });
      return;
    }

    const schedule = (delay: number) => {
      if (active) {
        pollTimer = window.setTimeout(poll, delay);
      }
    };

    async function poll() {
      const session = readPurchaseSession(storage);
      if (!session) {
        if (active) setState({ kind: "expired" });
        return;
      }

      requestController = new AbortController();
      const requestTimeout = window.setTimeout(
        () => requestController?.abort(),
        STATUS_TIMEOUT_MS,
      );

      try {
        const response = await fetch(
          `/cabinet/landing/purchase/${encodeURIComponent(session.token)}/reconcile`,
          {
            method: "POST",
            credentials: "same-origin",
            cache: "no-store",
            headers: { Accept: "application/json" },
            signal: requestController.signal,
          },
        );

        if (response.status === 404) {
          clearPurchaseSession(storage);
          if (active) setState({ kind: "expired" });
          return;
        }
        if (!response.ok) {
          throw new Error("status_unavailable");
        }

        const result = parsePublicStatus(await response.json());
        consecutiveFailures = 0;

        if (result.status === "delivered") {
          clearPurchaseSession(storage);
          if (!result.subscriptionUrl && result.purchaseKind !== "DEVICE_ADDON") {
            if (active) setState({ kind: "invalid_delivery" });
            return;
          }
          if (active) {
            setState({
              kind: "delivered",
              subscriptionUrl: result.subscriptionUrl,
              purchaseKind: result.purchaseKind,
            });
          }
          return;
        }

        if (result.status === "failed") {
          if (active) {
            setState({
              kind: "failed",
              supportReference: result.supportReference,
              purchaseKind: result.purchaseKind,
            });
          }
          return;
        }

        if (result.status === "expired") {
          clearPurchaseSession(storage);
          if (active) setState({ kind: "expired" });
          return;
        }

        if (active) {
          setState({
            kind: "pending",
            paid: result.status === "paid",
            temporarilyUnavailable: false,
            purchaseKind: result.purchaseKind,
          });
        }
        schedule(POLL_INTERVAL_MS);
      } catch {
        consecutiveFailures += 1;
        if (active) {
          setState((current) => ({
            kind: "pending",
            paid: current.kind === "pending" ? current.paid : false,
            temporarilyUnavailable: consecutiveFailures >= 2,
            purchaseKind: current.kind === "pending" ? current.purchaseKind : null,
          }));
        }
        schedule(RETRY_INTERVAL_MS);
      } finally {
        window.clearTimeout(requestTimeout);
      }
    }

    void poll();

    return () => {
      active = false;
      if (pollTimer !== undefined) window.clearTimeout(pollTimer);
      requestController?.abort();
    };
  }, []);

  async function copySubscription(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2_000);
    } catch {
      setCopied(false);
    }
  }

  const isDeviceAddon = statePurchaseKind(state) === "DEVICE_ADDON";
  const content = resultContent(state);

  return (
    <main className={`paymentResult paymentStatus paymentStatus--${state.kind}`}>
      <section aria-live="polite" aria-busy={state.kind === "checking" || state.kind === "pending"}>
        <span className="paymentResultIcon" aria-hidden="true">
          {state.kind === "delivered" ? <Check /> : null}
          {state.kind === "checking" || state.kind === "pending" ? <LoaderCircle className="paymentSpinner" /> : null}
          {state.kind !== "delivered" && state.kind !== "checking" && state.kind !== "pending" ? <CircleAlert /> : null}
        </span>

        <p className="paymentResultKicker">RES Connect · статус покупки</p>
        <h1>{content.title}</h1>
        <p>{content.description}</p>

        {state.kind === "checking" || state.kind === "pending" ? (
          <div className="paymentProgress" aria-label="Ход обработки платежа">
            <span className="isDone"><Check aria-hidden="true" /> Платёж создан</span>
            <span className={state.kind === "pending" && state.paid ? "isDone" : "isCurrent"}>
              {state.kind === "pending" && state.paid ? <Check aria-hidden="true" /> : <Clock3 aria-hidden="true" />}
              Подтверждение
            </span>
            <span className={state.kind === "pending" && state.paid ? "isCurrent" : ""}>
              <ShieldCheck aria-hidden="true" /> {isDeviceAddon ? "Лимит устройств" : "Ссылка доступа"}
            </span>
          </div>
        ) : null}

        {state.kind === "delivered" && state.purchaseKind === "DEVICE_ADDON" ? (
          <div className="subscriptionDelivery deviceAddonDelivery">
            <span><ShieldCheck aria-hidden="true" /> Лимит сохранён</span>
            <Link href="/cabinet">Открыть личный кабинет <ArrowRight aria-hidden="true" /></Link>
            <small>Лимит сохранён за аккаунтом. Если подписка успела истечь, он станет доступен после продления. Дата окончания не изменилась.</small>
          </div>
        ) : null}

        {state.kind === "delivered" && state.purchaseKind !== "DEVICE_ADDON" && state.subscriptionUrl ? (
          <div className="subscriptionDelivery">
            <span><ShieldCheck aria-hidden="true" /> Доступ готов</span>
            <a href={state.subscriptionUrl} target="_blank" rel="noopener noreferrer">
              Открыть ссылку подписки <ExternalLink aria-hidden="true" />
            </a>
            <button type="button" onClick={() => {
              if (state.subscriptionUrl) void copySubscription(state.subscriptionUrl);
            }}>
              <Copy aria-hidden="true" /> {copied ? "Скопировано" : "Скопировать ссылку"}
            </button>
            <small>Сохраните ссылку в надёжном месте. Не отправляйте её другим людям.</small>
          </div>
        ) : null}

        {state.kind === "missing" || state.kind === "expired" || state.kind === "failed" ? (
          <Link
            className="paymentPrimaryLink"
            href={DEVICE_ADDONS_ENABLED && state.kind === "failed" && state.purchaseKind === "DEVICE_ADDON" ? "/buy/res-connect?product=device" : "/buy/res-connect"}
          >
            {state.kind === "failed" ? "Попробовать снова" : "Вернуться к оплате"}
            <ArrowRight aria-hidden="true" />
          </Link>
        ) : null}

        {state.kind === "failed" && state.supportReference ? (
          <p className="paymentSupportReference">Номер обращения: <strong>{state.supportReference}</strong></p>
        ) : null}

        {state.kind === "failed" || state.kind === "invalid_delivery" || (state.kind === "pending" && state.temporarilyUnavailable) ? (
          <a className="paymentSupport" href={supportUrl} target="_blank" rel="noopener noreferrer">Написать поддержке</a>
        ) : null}

        <Link className="paymentHomeLink" href="/">На главную</Link>
      </section>
    </main>
  );
}

function parsePublicStatus(value: unknown): ParsedPublicStatus {
  if (typeof value !== "object" || value === null) {
    throw new Error("invalid_status");
  }

  const response = value as {
    status?: unknown;
    subscription_url?: unknown;
    support_reference?: unknown;
    purchase_kind?: unknown;
  };
  const allowedStatuses: ReadonlySet<unknown> = new Set([
    "pending",
    "paid",
    "delivered",
    "failed",
    "expired",
  ]);
  if (!allowedStatuses.has(response.status)) {
    throw new Error("invalid_status");
  }

  let subscriptionUrl: string | null = null;
  if (response.status === "delivered" && typeof response.subscription_url === "string") {
    try {
      const url = new URL(response.subscription_url);
      if (url.protocol === "https:" && url.hostname && !url.username && !url.password) {
        subscriptionUrl = url.toString();
      }
    } catch {
      subscriptionUrl = null;
    }
  }

  const supportReference =
    typeof response.support_reference === "string"
    && /^RES-[A-Z2-7]{12}$/.test(response.support_reference)
      ? response.support_reference
      : null;
  const purchaseKind = response.purchase_kind === "DEVICE_ADDON" ? "DEVICE_ADDON" : null;

  return { status: response.status as PublicStatus, subscriptionUrl, supportReference, purchaseKind };
}

function resultContent(state: ResultState): { title: string; description: string } {
  const isDeviceAddon = statePurchaseKind(state) === "DEVICE_ADDON";
  switch (state.kind) {
    case "checking":
      return { title: "Проверяем платёж", description: "Это обычно занимает несколько секунд. Не закрывайте вкладку." };
    case "pending":
      if (state.temporarilyUnavailable) {
        return {
          title: "Проверка продолжается",
          description: isDeviceAddon
            ? "Связь со статусом временно прервалась. Мы проверяем увеличение лимита автоматически; оплачивать ещё раз не нужно."
            : "Связь со статусом временно прервалась. Мы автоматически повторяем запрос; оплачивать ещё раз не нужно.",
        };
      }
      if (state.paid) {
        return {
          title: "Платёж подтверждён",
          description: isDeviceAddon
            ? "Увеличиваем лимит устройств. Результат появится здесь автоматически."
            : "Готовим персональную ссылку доступа. Она появится здесь автоматически.",
        };
      }
      return {
        title: "Ожидаем подтверждение",
        description: isDeviceAddon
          ? "Банк или платёжный сервис ещё обрабатывает доплату за устройства. Страница обновится сама."
          : "Банк или платёжный сервис ещё обрабатывает операцию. Страница обновится сама.",
      };
    case "delivered":
      return isDeviceAddon
        ? { title: "Лимит устройств сохранён", description: "Дополнительный слот закреплён за аккаунтом. Срок подписки не изменился." }
        : { title: "Подключение готово", description: "Платёж подтверждён, а ссылка создана. Откройте её на нужном устройстве." };
    case "failed":
      return isDeviceAddon
        ? { title: "Лимит не увеличен", description: "Платёж не завершён. Если деньги списались, не повторяйте оплату и обратитесь в поддержку." }
        : { title: "Платёж не завершён", description: "Доступ не создан. Если деньги списались, не повторяйте оплату и обратитесь в поддержку." };
    case "expired":
      return { title: "Сессия покупки завершена", description: "Секрет возврата истёк или уже удалён. Для новой покупки вернитесь к выбору тарифа." };
    case "missing":
      return { title: "Покупка не найдена в этой вкладке", description: "Откройте эту страницу через возврат с оплаты в той же вкладке, где начинали покупку." };
    case "invalid_delivery":
      return { title: "Платёж принят", description: "Ссылка доступа пока недоступна для безопасного показа. Не оплачивайте повторно — напишите поддержке." };
  }
}

function statePurchaseKind(state: ResultState): PurchaseKind {
  return "purchaseKind" in state ? state.purchaseKind : null;
}
