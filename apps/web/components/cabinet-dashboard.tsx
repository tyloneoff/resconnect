"use client";

import Link from "next/link";
import Image from "next/image";
import {
  ArrowRight,
  BarChart3,
  CheckCircle2,
  Copy,
  CreditCard,
  ExternalLink,
  Gauge,
  Gift,
  Laptop,
  LogOut,
  Mail,
  RefreshCw,
  Send,
  ShieldCheck,
  Smartphone,
  Trash2,
  UserRound,
  Wifi,
} from "lucide-react";
import { type FormEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { DEVICE_ADDONS_ENABLED, SUPPORT_URL } from "@/lib/public-config";
import { Brand } from "./brand";
import {
  authenticateEmailSession,
  authenticateTelegramMiniApp,
  logoutSession,
  pollTelegramBrowserLogin,
  startTelegramBrowserLogin,
  startTelegramOIDCLogin,
  takeTelegramOIDCError,
  type TelegramBrowserLoginRequest,
  type TelegramSession,
} from "@/lib/telegram-session";

type Subscription = {
  status?: string;
  access_type?: "PAID" | "TRIAL" | "MANUAL";
  tariff?: { name?: string } | null;
  expires_at?: string | null;
  subscription_url?: string | null;
  devices_count?: number;
  device_limit?: number | null;
  traffic_limit_bytes?: number;
  used_traffic_bytes?: number;
  last_activity?: string | null;
  source?: string;
};

type Statistics = {
  categories?: string[];
  traffic?: number[];
  top_nodes?: Array<{ name?: string; countryCode?: string; value?: number }>;
  used_traffic_bytes?: number;
  requests_count?: number;
  last_request_at?: string | null;
};

type Device = {
  id: string;
  display_name?: string;
  device_os?: string;
  device_model?: string | null;
  app_name?: string | null;
  app_version?: string | null;
  last_seen_at?: string | null;
};

type CabinetData = {
  subscription: Subscription;
  statistics: Statistics;
  devices: Device[];
};

type DeviceDeleteResponse = {
  status?: unknown;
  devices?: unknown;
  devices_count?: unknown;
};

type TrialState = {
  state: string;
  source: string | null;
  offer_available: boolean;
  can_claim: boolean;
  promo_can_redeem: boolean;
  reason: string | null;
  expires_at: string | null;
};

type TrialMessage = {
  tone: "success" | "error";
  text: string;
};

type CabinetState =
  | { kind: "loading" }
  | { kind: "telegram_required" }
  | { kind: "consent_required"; session: TelegramSession }
  | { kind: "ready"; session: TelegramSession; data: CabinetData }
  | { kind: "error" };

type DashboardTab = "overview" | "devices" | "profile";

async function loadCabinet(): Promise<CabinetState> {
  try {
    return await loadAuthenticatedCabinet(await authenticateTelegramMiniApp());
  } catch (error) {
    return {
      kind:
        error instanceof Error && error.message === "telegram_required"
          ? "telegram_required"
          : "error",
    };
  }
}

async function authorizedJson<T>(
  path: string,
  accessToken: string,
  fallback?: T,
): Promise<T> {
  try {
    const response = await fetch(path, {
      cache: "no-store",
      headers: {
        Authorization: `Bearer ${accessToken}`,
        Accept: "application/json",
      },
    });
    if (!response.ok) throw new Error("request_failed");
    return await response.json() as T;
  } catch (error) {
    if (fallback !== undefined) return fallback;
    throw error;
  }
}

async function loadAuthenticatedCabinet(
  session: TelegramSession,
): Promise<CabinetState> {
  if (!session.cabinetAuthorized) return { kind: "consent_required", session };
  try {
    const [subscription, statistics, devices] = await Promise.all([
      authorizedJson<Subscription>("/api/v1/me/subscription", session.accessToken),
      authorizedJson<Statistics>(
        "/api/v1/me/statistics",
        session.accessToken,
        { traffic: [], categories: [], top_nodes: [] },
      ),
      authorizedJson<Device[]>("/api/v1/me/devices", session.accessToken, []),
    ]);
    return {
      kind: "ready",
      session,
      data: { subscription, statistics, devices },
    };
  } catch {
    return { kind: "error" };
  }
}

export function CabinetDashboard() {
  const [state, setState] = useState<CabinetState>({ kind: "loading" });
  const [tab, setTab] = useState<DashboardTab>("overview");
  const [loggingOut, setLoggingOut] = useState(false);

  useEffect(() => {
    let active = true;
    void loadCabinet().then((next) => { if (active) setState(next); });
    return () => { active = false; };
  }, []);

  async function signOut() {
    if (state.kind !== "ready") return;
    setLoggingOut(true);
    try {
      await logoutSession(state.session);
    } finally {
      setLoggingOut(false);
      setState({ kind: "telegram_required" });
      setTab("overview");
    }
  }

  function replaceDevices(devices: Device[]) {
    setState((current) => {
      if (current.kind !== "ready") return current;
      return {
        ...current,
        data: {
          ...current.data,
          devices,
          subscription: {
            ...current.data.subscription,
            devices_count: devices.length,
          },
        },
      };
    });
  }

  function replaceSubscription(subscription: Subscription) {
    setState((current) => {
      if (current.kind !== "ready") return current;
      return {
        ...current,
        data: {
          ...current.data,
          subscription: { ...current.data.subscription, ...subscription },
        },
      };
    });
  }

  if (state.kind !== "ready") {
    return (
      <main className="cabinetPage cabinetAuthPage">
        <header className="cabinetHeader">
          <Link href="/" aria-label="RES Connect — на главную"><Brand /></Link>
          <span><ShieldCheck /> Защищённый вход</span>
        </header>
        <section className="cabinetAuthCard">
          {state.kind === "loading" ? (
            <div className="cabinetLoading">
              <RefreshCw aria-hidden="true" />
              <p>Проверяем авторизацию и загружаем кабинет…</p>
            </div>
          ) : null}
          {state.kind === "telegram_required" ? (
            <TelegramRequired
              onAuthenticated={(session) => {
                void loadAuthenticatedCabinet(session).then(setState);
              }}
            />
          ) : null}
          {state.kind === "consent_required" ? (
            <>
              <p className="cabinetEyebrow">Почти готово</p>
              <h1>Подтвердите документы</h1>
              <p>Вернитесь в бот и примите пользовательское соглашение и обработку персональных данных. После этого откройте кабинет снова.</p>
              <a className="cabinetPay" href="https://t.me/example_vpn_bot" target="_blank" rel="noreferrer">
                <Send /> Перейти в Telegram <ArrowRight />
              </a>
            </>
          ) : null}
          {state.kind === "error" ? (
            <>
              <p className="cabinetEyebrow">Не удалось подключиться</p>
              <h1>Кабинет временно недоступен</h1>
              <p>Обновите страницу. Если ошибка повторится, напишите поддержке — данные подписки не потеряны.</p>
              <button className="cabinetRetry" type="button" onClick={() => {
                setState({ kind: "loading" });
                void loadCabinet().then(setState);
              }}><RefreshCw /> Повторить</button>
            </>
          ) : null}
        </section>
      </main>
    );
  }

  const { session, data } = state;
  const subscription = data.subscription;
  const daysLeft = subscriptionDaysLeft(subscription.expires_at);
  const status = normalizedStatus(subscription.status);

  return (
    <main className="cabinetPage">
      <header className="cabinetHeader cabinetHeaderWide">
        <Link href="/" aria-label="RES Connect — на главную"><Brand /></Link>
        <div>
          <span><ShieldCheck /> Защищённая сессия</span>
          <button type="button" onClick={signOut} disabled={loggingOut}>
            <LogOut /> {loggingOut ? "Выходим…" : "Выйти"}
          </button>
        </div>
      </header>

      <div className="cabinetShell">
        <aside className="cabinetSidebar">
          <div className="cabinetIdentity">
            <Avatar session={session} />
            <div>
              <strong>{session.user.display_name}</strong>
              <span>{session.user.telegram_id ? `ID ${session.user.telegram_id}` : session.user.email}</span>
            </div>
          </div>

          <nav className="cabinetNav" aria-label="Разделы кабинета">
            <TabButton active={tab === "overview"} onClick={() => setTab("overview")} icon={<Gauge />}>Обзор</TabButton>
            <TabButton active={tab === "devices"} onClick={() => setTab("devices")} icon={<Laptop />}>
              Устройства <small>{data.devices.length}</small>
            </TabButton>
            <TabButton active={tab === "profile"} onClick={() => setTab("profile")} icon={<UserRound />}>Профиль</TabButton>
          </nav>

          <div className="cabinetSidebarPlan">
            <span className={`cabinetStatus cabinetStatus--${status.tone}`}>{status.label}</span>
            <strong>{daysLeft === null ? "Срок не указан" : `${daysLeft} ${dayWord(daysLeft)}`}</strong>
            <small>{formatExpiry(subscription.expires_at)}</small>
            <Link href="/buy/res-connect"><CreditCard /> Продлить</Link>
          </div>
        </aside>

        <section className="cabinetWorkspace">
          <div className="cabinetWelcome">
            <div>
              <p className="cabinetEyebrow">Личный кабинет</p>
              <h1>Добрый день, {firstName(session.user.display_name)}</h1>
              <p>Всё о подписке, трафике и подключённых устройствах — в одном месте.</p>
            </div>
            <Link className="cabinetPrimaryAction" href="/buy/res-connect">
              <CreditCard /> Купить или продлить <ArrowRight />
            </Link>
          </div>

          <div className="cabinetMobileTabs" role="tablist" aria-label="Разделы кабинета">
            {(["overview", "devices", "profile"] as const).map((value) => (
              <button
                key={value}
                type="button"
                role="tab"
                aria-selected={tab === value}
                onClick={() => setTab(value)}
              >
                {value === "overview" ? "Обзор" : value === "devices" ? "Устройства" : "Профиль"}
              </button>
            ))}
          </div>

          {tab === "overview" ? (
            <Overview session={session} data={data} daysLeft={daysLeft} />
          ) : null}
          {tab === "devices" ? (
            <DevicesPanel
              devices={data.devices}
              subscription={subscription}
              accessToken={session.accessToken}
              canDeleteDevices={session.user.segment !== "LEGACY"}
              canBuyDeviceAddons={
                DEVICE_ADDONS_ENABLED
                && session.user.segment?.toUpperCase() === "COMMERCIAL"
                && session.checkoutAuthorized
                && Boolean(session.checkoutToken)
                && subscription.source === "remnawave"
                && isPaidSubscriptionActive(subscription)
                && hasFutureSubscriptionExpiry(subscription)
              }
              onDevicesChanged={replaceDevices}
            />
          ) : null}
          {tab === "profile" ? (
            <section className="cabinetPanel cabinetProfilePanel">
              <div className="cabinetSectionHeading">
                <div><span>Профиль</span><h2>Контакты и уведомления</h2></div>
                <Mail />
              </div>
              <EmailLinkForm session={session} />
              <p className="cabinetPrivacyNote">Email используется только для входа, чеков и сервисных уведомлений. Мы не передаём его Telegram или рекламным системам.</p>
              <TrialPromoForm
                accessToken={session.accessToken}
                subscription={subscription}
                onSubscriptionChanged={replaceSubscription}
              />
            </section>
          ) : null}
        </section>
      </div>
    </main>
  );
}

function Overview({
  session,
  data,
  daysLeft,
}: {
  session: TelegramSession;
  data: CabinetData;
  daysLeft: number | null;
}) {
  const { subscription, statistics } = data;
  const used = statistics.used_traffic_bytes ?? subscription.used_traffic_bytes ?? 0;
  const limit = subscription.traffic_limit_bytes ?? 0;
  const deviceLimit = effectiveDeviceLimit(subscription.device_limit);
  const traffic = statistics.traffic ?? [];

  return (
    <>
      <div className="cabinetMetricGrid">
        <article className="cabinetMetric cabinetMetricAccent">
          <span><Wifi /> Подписка</span>
          <strong>{normalizedStatus(subscription.status).label}</strong>
          <small>{daysLeft === null ? formatExpiry(subscription.expires_at) : `до ${formatDate(subscription.expires_at)}`}</small>
        </article>
        <article className="cabinetMetric">
          <span><BarChart3 /> Использовано</span>
          <strong>{formatBytes(used)}</strong>
          <small>{limit > 0 ? `из ${formatBytes(limit)}` : "без ограничения трафика"}</small>
        </article>
        <article className="cabinetMetric">
          <span><Smartphone /> Устройства</span>
          <strong title={deviceLimit === null ? "Без ограничения устройств" : undefined}>{deviceUsage(data.devices.length, deviceLimit)}</strong>
          <small>{deviceAvailability(data.devices.length, deviceLimit)}</small>
        </article>
        <article className="cabinetMetric">
          <span><Gauge /> Запросы</span>
          <strong>{statistics.requests_count ?? 0}</strong>
          <small>{formatLastActivity(statistics.last_request_at ?? subscription.last_activity)}</small>
        </article>
      </div>

      <div className="cabinetOverviewGrid">
        <section className="cabinetPanel cabinetTrafficPanel">
          <div className="cabinetSectionHeading">
            <div><span>Последние 14 дней</span><h2>Использование трафика</h2></div>
            <strong>{formatBytes(used)}</strong>
          </div>
          <TrafficChart values={traffic} labels={statistics.categories ?? []} />
        </section>

        <section className="cabinetPanel cabinetActionsPanel">
          <div className="cabinetSectionHeading">
            <div><span>Быстрый доступ</span><h2>Подписка</h2></div>
          </div>
          {subscription.subscription_url ? (
            <a href={subscription.subscription_url} target="_blank" rel="noopener noreferrer">
              <ExternalLink /><span><b>Открыть подписку</b><small>Добавить в приложение</small></span><ArrowRight />
            </a>
          ) : (
            <Link href="/buy/res-connect">
              <CreditCard /><span><b>Оформить подписку</b><small>Выбрать срок и оплатить</small></span><ArrowRight />
            </Link>
          )}
          <button
            type="button"
            onClick={() => void copyText(subscription.subscription_url ?? "")}
            disabled={!subscription.subscription_url}
          >
            <Copy /><span><b>Скопировать ссылку</b><small>В буфер обмена</small></span><ArrowRight />
          </button>
          <a href={SUPPORT_URL} target="_blank" rel="noopener noreferrer">
            <Send /><span><b>Поддержка</b><small>Ответим в Telegram</small></span><ArrowRight />
          </a>
        </section>
      </div>

      <section className="cabinetPanel cabinetNotice">
        <div><CheckCircle2 /><span><b>Уведомления включены</b><small>Напомним об окончании подписки за 7, 3 и 1 день в Telegram{session.user.email ? " и по email" : ""}.</small></span></div>
        {!session.user.email ? <button type="button" onClick={() => document.querySelector<HTMLButtonElement>('[aria-label="Разделы кабинета"] button:last-child')?.click()}>Добавить email</button> : null}
      </section>
    </>
  );
}

function TrafficChart({ values, labels }: { values: number[]; labels: string[] }) {
  const points = useMemo(() => {
    const source = values.length > 1 ? values.slice(-14) : [0, 0];
    const max = Math.max(...source, 1);
    return source.map((value, index) => {
      const x = (index / Math.max(source.length - 1, 1)) * 100;
      const y = 88 - (value / max) * 70;
      return `${x.toFixed(2)},${y.toFixed(2)}`;
    }).join(" ");
  }, [values]);

  return (
    <div className="trafficChart">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label="График использования трафика">
        <defs>
          <linearGradient id="traffic-fill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="#c8ff32" stopOpacity=".32" />
            <stop offset="1" stopColor="#c8ff32" stopOpacity="0" />
          </linearGradient>
        </defs>
        <line x1="0" y1="18" x2="100" y2="18" />
        <line x1="0" y1="53" x2="100" y2="53" />
        <line x1="0" y1="88" x2="100" y2="88" />
        <polygon points={`0,100 ${points} 100,100`} fill="url(#traffic-fill)" />
        <polyline points={points} />
      </svg>
      <div><span>{shortChartLabel(labels.at(-14))}</span><span>{shortChartLabel(labels.at(-7))}</span><span>{shortChartLabel(labels.at(-1))}</span></div>
    </div>
  );
}

function DevicesPanel({
  devices,
  subscription,
  accessToken,
  canDeleteDevices,
  canBuyDeviceAddons,
  onDevicesChanged,
}: {
  devices: Device[];
  subscription: Subscription;
  accessToken: string;
  canDeleteDevices: boolean;
  canBuyDeviceAddons: boolean;
  onDevicesChanged: (devices: Device[]) => void;
}) {
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const deviceLimit = effectiveDeviceLimit(subscription.device_limit);
  const limitReached = deviceLimit !== null && devices.length >= deviceLimit;

  async function deleteDevice(device: Device) {
    if (deletingId || !window.confirm(`Удалить устройство «${device.display_name || device.device_model || "Устройство"}»? Для повторного подключения потребуется снова открыть подписку в приложении.`)) return;
    setDeletingId(device.id);
    setMessage(null);
    try {
      const response = await fetch(`/api/v1/me/devices/${encodeURIComponent(device.id)}`, {
        method: "DELETE",
        headers: {
          Authorization: `Bearer ${accessToken}`,
          Accept: "application/json",
        },
      });
      if (!response.ok) {
        throw new Error(await responseDetail(response, "Не удалось удалить устройство."));
      }
      const body = await response.json() as DeviceDeleteResponse;
      if (!Array.isArray(body.devices)) throw new Error("Сервис вернул некорректный список устройств.");
      const nextDevices = body.devices.filter(
        (candidate): candidate is Device => Boolean(
          candidate
          && typeof candidate === "object"
          && typeof (candidate as { id?: unknown }).id === "string",
        ),
      );
      if (nextDevices.length !== body.devices.length) throw new Error("Сервис вернул некорректный список устройств.");
      onDevicesChanged(nextDevices);
      setMessage(deviceLimit === null
        ? `Устройство удалено. Подключено: ${nextDevices.length}, без ограничения по количеству.`
        : `Устройство удалено. Подключено: ${nextDevices.length} из ${deviceLimit}.`);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Не удалось удалить устройство.");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <section className="cabinetPanel cabinetDevicesPanel">
      <div className="cabinetSectionHeading">
        <div><span>Подключения</span><h2>Ваши устройства</h2></div>
        <strong title={deviceLimit === null ? "Без ограничения устройств" : undefined}>{deviceUsage(devices.length, deviceLimit)}</strong>
      </div>
      <div className="cabinetDeviceList">
        {devices.length ? devices.map((device) => (
          <article key={device.id}>
            <span>{/ios|android|phone/i.test(`${device.device_os} ${device.device_model}`) ? <Smartphone /> : <Laptop />}</span>
            <div>
              <strong>{device.display_name || device.device_model || "Устройство"}</strong>
              <small>{[device.device_os, device.app_name, device.app_version].filter(Boolean).join(" · ") || "RES Connect"}</small>
            </div>
            <footer>
              <time>{formatLastActivity(device.last_seen_at)}</time>
              {canDeleteDevices ? (
                <button
                  type="button"
                  onClick={() => void deleteDevice(device)}
                  disabled={deletingId !== null}
                  aria-label={`Удалить устройство ${device.display_name || device.device_model || "Устройство"}`}
                >
                  {deletingId === device.id ? <RefreshCw className="isSpinning" /> : <Trash2 />}
                  <span>{deletingId === device.id ? "Удаляем…" : "Удалить"}</span>
                </button>
              ) : null}
            </footer>
          </article>
        )) : (
          <div className="cabinetEmptyState">
            <Laptop />
            <strong>Устройств пока нет</strong>
            <p>Откройте ссылку подписки и добавьте её в совместимое приложение.</p>
          </div>
        )}
      </div>
      {!canDeleteDevices && devices.length ? (
        <p className="cabinetDeviceMessage">Устройства ранее импортированной подписки защищены от изменений. Для удаления обратитесь в поддержку.</p>
      ) : null}
      {message ? <p className="cabinetDeviceMessage" role="status">{message}</p> : null}
      {limitReached ? (
        <div className="cabinetDeviceAddon">
          <div>
            <Smartphone />
            <span>
              <strong>Лимит устройств достигнут</strong>
              <small>{canBuyDeviceAddons
                ? "Добавьте ещё одно устройство за 49 ₽. Срок подписки не изменится."
                : canDeleteDevices
                  ? "Удалите одно из подключённых устройств, чтобы освободить место."
                  : "Чтобы освободить место для нового устройства, обратитесь в поддержку."}</small>
            </span>
          </div>
          {canBuyDeviceAddons ? <Link href="/buy/res-connect?product=device">Добавить за 49 ₽ <ArrowRight /></Link> : null}
        </div>
      ) : (
        <div className="cabinetDeviceLinks">
          {subscription.subscription_url ? (
            <a className="cabinetDevicesHelp" href={subscription.subscription_url} target="_blank" rel="noopener noreferrer">
              Подключить новое устройство <ExternalLink />
            </a>
          ) : (
            <Link className="cabinetDevicesHelp" href="/buy/res-connect">Купить подписку для подключения <ArrowRight /></Link>
          )}
          <Link className="cabinetDevicesGuide" href="/help#connection">Инструкция по подключению</Link>
        </div>
      )}
    </section>
  );
}

function Avatar({ session }: { session: TelegramSession }) {
  if (session.user.telegram_photo_url) {
    return <Image className="cabinetAvatar" src={session.user.telegram_photo_url} alt="" width={48} height={48} unoptimized referrerPolicy="no-referrer" />;
  }
  return <span className="cabinetAvatar cabinetAvatarFallback">{initials(session.user.display_name)}</span>;
}

function TabButton({
  active,
  onClick,
  icon,
  children,
}: {
  active: boolean;
  onClick: () => void;
  icon: ReactNode;
  children: ReactNode;
}) {
  return <button type="button" className={active ? "isActive" : ""} onClick={onClick}>{icon}<span>{children}</span></button>;
}

type EmailStartResponse = { request_id?: unknown };
type EmailVerifyResponse = { email?: unknown };

async function responseDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object" && typeof (body as { detail?: unknown }).detail === "string") {
      return (body as { detail: string }).detail;
    }
  } catch {}
  return fallback;
}

function EmailLinkForm({ session }: { session: TelegramSession }) {
  const [email, setEmail] = useState(session.user.email ?? "");
  const [verifiedEmail, setVerifiedEmail] = useState<string | null>(session.user.email);
  const [requestId, setRequestId] = useState<string | null>(null);
  const [pendingEmail, setPendingEmail] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [editing, setEditing] = useState(!session.user.email);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const authorization = { Authorization: `Bearer ${session.accessToken}` };

  async function startVerification(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const response = await fetch("/api/v1/me/email/start", {
        method: "POST",
        headers: { ...authorization, "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
      if (!response.ok) throw new Error(await responseDetail(response, "Не удалось отправить код."));
      const body = await response.json() as EmailStartResponse;
      if (typeof body.request_id !== "string") throw new Error("Сервис вернул некорректный ответ.");
      setRequestId(body.request_id);
      setPendingEmail(email.trim().toLowerCase());
      setCode("");
      setMessage("Код отправлен. Он действует 10 минут.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Не удалось отправить код.");
    } finally { setBusy(false); }
  }

  async function verifyEmail(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!requestId) return;
    setBusy(true);
    setMessage(null);
    try {
      const response = await fetch("/api/v1/me/email/verify", {
        method: "POST",
        headers: { ...authorization, "Content-Type": "application/json" },
        body: JSON.stringify({ request_id: requestId, code }),
      });
      if (!response.ok) throw new Error(await responseDetail(response, "Не удалось подтвердить email."));
      const body = await response.json() as EmailVerifyResponse;
      const savedEmail = typeof body.email === "string" ? body.email : pendingEmail;
      setVerifiedEmail(savedEmail);
      setEmail(savedEmail ?? "");
      setRequestId(null);
      setPendingEmail(null);
      setEditing(false);
      setMessage("Email подтверждён. Сервисные уведомления включены.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Не удалось подтвердить email.");
    } finally { setBusy(false); }
  }

  return <section className="cabinetEmail" aria-labelledby="email-title">
    <div className="cabinetEmailHeading"><Mail /><div><h3 id="email-title">Email</h3><p>Для входа, чеков и уведомлений об окончании подписки.</p></div></div>
    {verifiedEmail && !editing ? <div className="cabinetEmailSaved"><span><CheckCircle2 /> {verifiedEmail}</span><button type="button" onClick={() => { setEditing(true); setMessage(null); }}>Изменить</button></div> : null}
    {editing && !requestId ? <form className="cabinetEmailForm" onSubmit={startVerification}>
      <label htmlFor="cabinet-email">Email<input id="cabinet-email" type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} placeholder="you@example.com" required /></label>
      <button type="submit" disabled={busy}>{busy ? "Отправляем…" : "Получить код"}</button>
    </form> : null}
    {editing && requestId ? <form className="cabinetEmailForm" onSubmit={verifyEmail}>
      <p className="cabinetEmailPending">Введите код, отправленный на {pendingEmail}.</p>
      <label htmlFor="cabinet-email-code">Код из письма<input id="cabinet-email-code" type="text" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} value={code} onChange={(event) => setCode(event.target.value.replace(/\D/g, ""))} placeholder="000000" required /></label>
      <div className="cabinetEmailActions"><button type="submit" disabled={busy || code.length !== 6}>{busy ? "Проверяем…" : "Подтвердить"}</button><button type="button" className="cabinetEmailSecondary" onClick={() => { setRequestId(null); setCode(""); }} disabled={busy}>Другой email</button></div>
    </form> : null}
    {message ? <p className="cabinetEmailMessage" role="status">{message}</p> : null}
  </section>;
}

function TrialPromoForm({
  accessToken,
  subscription,
  onSubscriptionChanged,
}: {
  accessToken: string;
  subscription: Subscription;
  onSubscriptionChanged: (subscription: Subscription) => void;
}) {
  const [trial, setTrial] = useState<TrialState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState<"claim" | "promo" | null>(null);
  const [message, setMessage] = useState<TrialMessage | null>(null);
  const paidSubscriptionActive = isPaidSubscriptionActive(subscription);
  const activationInProgress = trial?.state.trim().toUpperCase() === "PROVISIONING"
    && trial.source?.trim().toUpperCase() === "ONBOARDING";
  const canRedeemPromo = Boolean(
    !paidSubscriptionActive
    && trial?.promo_can_redeem,
  );
  const canClaimWelcome = Boolean(!paidSubscriptionActive && trial?.can_claim && trial?.offer_available);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setLoading(true);
    setLoadError(null);

    void requestTrialState(accessToken, controller.signal)
      .then((next) => {
        if (active) setTrial(next);
      })
      .catch((error: unknown) => {
        if (!active || controller.signal.aborted) return;
        setLoadError(error instanceof Error ? error.message : "Не удалось проверить пробный доступ.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [accessToken, loadAttempt]);

  async function refreshAfterActivation(fallback: TrialState) {
    setTrial(fallback);
    const [subscriptionResult, trialResult] = await Promise.allSettled([
      requestSubscription(accessToken),
      requestTrialState(accessToken),
    ]);
    const nextTrial = trialResult.status === "fulfilled" ? trialResult.value : fallback;
    setTrial(nextTrial);
    if (subscriptionResult.status === "fulfilled") {
      onSubscriptionChanged(subscriptionResult.value);
    }
    return {
      expiresAt: nextTrial.expires_at,
      subscriptionUpdated: subscriptionResult.status === "fulfilled",
    };
  }

  async function handleTrialMutationFailure(error: unknown, fallback: string) {
    const text = error instanceof Error ? error.message : fallback;
    setMessage({ tone: "error", text });
    if (!(error instanceof TrialRequestError) || error.status !== 409) return;

    setTrial((current) => ({
      state: "BLOCKED",
      source: current?.source ?? null,
      offer_available: false,
      can_claim: false,
      promo_can_redeem: false,
      reason: "NOT_ELIGIBLE",
      expires_at: current?.expires_at ?? null,
    }));
    try {
      setTrial(await requestTrialState(accessToken));
    } catch {}
  }

  async function claimTrial() {
    if (busy || !canClaimWelcome) return;
    setBusy("claim");
    setMessage(null);
    try {
      const response = await trialPost("/api/v1/me/trial/claim", accessToken, {});
      const fallback = await mutationTrialState(response, "CLAIMED");
      const refreshed = await refreshAfterActivation(fallback);
      setMessage({
        tone: "success",
        text: refreshed.subscriptionUpdated
          ? `Бесплатный день активирован${trialExpirySuffix(refreshed.expiresAt)}.`
          : "Бесплатный день активирован, но статус кабинета пока не обновился. Перезагрузите страницу чуть позже.",
      });
    } catch (error) {
      await handleTrialMutationFailure(error, "Не удалось активировать бесплатный день.");
    } finally {
      setBusy(null);
    }
  }

  async function redeemPromo(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const normalizedCode = code.trim().toUpperCase();
    if (!normalizedCode || busy || !canRedeemPromo) return;
    setBusy("promo");
    setMessage(null);
    try {
      const response = await trialPost(
        "/api/v1/me/promo-codes/redeem",
        accessToken,
        { code: normalizedCode },
      );
      const fallback = await mutationTrialState(response, "CLAIMED");
      const refreshed = await refreshAfterActivation(fallback);
      setCode("");
      setMessage({
        tone: "success",
        text: refreshed.subscriptionUpdated
          ? "Промокод применён. Статус подписки обновлён."
          : "Промокод применён, но статус кабинета пока не обновился. Перезагрузите страницу чуть позже.",
      });
    } catch (error) {
      await handleTrialMutationFailure(error, "Не удалось применить промокод.");
    } finally {
      setBusy(null);
    }
  }

  return <section className="cabinetTrialPromo" aria-labelledby="trial-promo-title" aria-busy={loading || busy !== null}>
    <div className="cabinetTrialPromoHeading">
      <Gift />
      <div><h3 id="trial-promo-title">Пробный доступ и промокод</h3><p>Предложения привязаны к вашему аккаунту и применяются только один раз.</p></div>
    </div>

    {loading ? <p className="cabinetTrialStatus" role="status" aria-live="polite">Проверяем доступные предложения…</p> : null}
    {!loading && loadError ? <div className="cabinetTrialLoadError">
      <p role="alert">{loadError}</p>
      <button type="button" onClick={() => setLoadAttempt((value) => value + 1)}>Повторить</button>
    </div> : null}

    {!loading && !loadError && canClaimWelcome ? (
      <div className="cabinetTrialOffer">
        <div>
          <strong>{activationInProgress ? "Повторить активацию" : "1 день бесплатно"}</strong>
          <p>{activationInProgress
            ? "Предыдущая попытка не завершилась. Повторный запрос безопасно продолжит активацию."
            : "Попробуйте RES Connect без оплаты. Доступ начнёт действовать сразу после активации."}</p>
        </div>
        <button type="button" onClick={() => void claimTrial()} disabled={busy !== null}>
          {busy === "claim"
            ? (activationInProgress ? "Завершаем активацию…" : "Активируем…")
            : (activationInProgress ? "Повторить активацию" : "Получить бесплатный день")}
        </button>
      </div>
    ) : null}

    {!loading && !loadError && canRedeemPromo ? <>
      {canClaimWelcome ? <div className="cabinetPromoDivider"><span>или используйте промокод</span></div> : null}
      <form className="cabinetPromoForm" onSubmit={redeemPromo}>
        <label htmlFor="cabinet-promo-code">Промокод</label>
        <div className="cabinetPromoControls">
          <input
            id="cabinet-promo-code"
            type="text"
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            maxLength={64}
            value={code}
            onChange={(event) => setCode(event.target.value.toUpperCase())}
            placeholder="RESCONNECT"
            aria-describedby="cabinet-promo-hint"
            disabled={busy !== null}
          />
          <button type="submit" disabled={busy !== null || !code.trim()}>
            {busy === "promo" ? "Применяем…" : "Применить"}
          </button>
        </div>
        <small id="cabinet-promo-hint">До 64 символов. Регистр букв не важен.</small>
      </form>
    </> : null}

    {!loading && !loadError && !canClaimWelcome && !canRedeemPromo ? <p className="cabinetTrialStatus" role="status" aria-live="polite">
      {trialStatusText(trial, paidSubscriptionActive)}
    </p> : null}

    {message ? <p
      className={`cabinetTrialMessage cabinetTrialMessage--${message.tone}`}
      role={message.tone === "error" ? "alert" : "status"}
      aria-live={message.tone === "error" ? "assertive" : "polite"}
    >{message.text}</p> : null}
  </section>;
}

async function requestTrialState(accessToken: string, signal?: AbortSignal): Promise<TrialState> {
  const response = await fetch("/api/v1/me/trial", {
    cache: "no-store",
    signal,
    headers: { Authorization: `Bearer ${accessToken}`, Accept: "application/json" },
  });
  if (!response.ok) throw new Error(await responseDetail(response, "Не удалось проверить пробный доступ."));
  const parsed = parseTrialState(await response.json());
  if (!parsed) throw new Error("Сервис вернул некорректный статус пробного доступа.");
  return parsed;
}

async function requestSubscription(accessToken: string): Promise<Subscription> {
  const response = await fetch("/api/v1/me/subscription", {
    cache: "no-store",
    headers: { Authorization: `Bearer ${accessToken}`, Accept: "application/json" },
  });
  if (!response.ok) throw new Error(await responseDetail(response, "Не удалось обновить статус подписки."));
  const body: unknown = await response.json();
  if (!body || typeof body !== "object") throw new Error("Сервис вернул некорректный статус подписки.");
  return body as Subscription;
}

async function trialPost(path: string, accessToken: string, body: Record<string, string>): Promise<Response> {
  const response = await fetch(path, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${accessToken}`,
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    throw new TrialRequestError(
      await responseDetail(response, "Не удалось применить предложение."),
      response.status,
    );
  }
  return response;
}

class TrialRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "TrialRequestError";
  }
}

async function mutationTrialState(response: Response, fallbackState: string): Promise<TrialState> {
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {}
  if (body && typeof body === "object") {
    const candidate = body as { state?: unknown; expires_at?: unknown };
    if (typeof candidate.state === "string") {
      return {
        state: candidate.state,
        source: null,
        offer_available: false,
        can_claim: false,
        promo_can_redeem: false,
        reason: null,
        expires_at: typeof candidate.expires_at === "string" ? candidate.expires_at : null,
      };
    }
  }
  return { state: fallbackState, source: null, offer_available: false, can_claim: false, promo_can_redeem: false, reason: null, expires_at: null };
}

function parseTrialState(value: unknown): TrialState | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as Record<string, unknown>;
  if (
    typeof candidate.state !== "string"
    || typeof candidate.offer_available !== "boolean"
    || typeof candidate.can_claim !== "boolean"
    || typeof candidate.promo_can_redeem !== "boolean"
  ) return null;
  return {
    state: candidate.state,
    source: typeof candidate.source === "string" ? candidate.source : null,
    offer_available: candidate.offer_available,
    can_claim: candidate.can_claim,
    promo_can_redeem: candidate.promo_can_redeem,
    reason: typeof candidate.reason === "string" ? candidate.reason : null,
    expires_at: typeof candidate.expires_at === "string" ? candidate.expires_at : null,
  };
}

function trialStatusText(trial: TrialState | null, paidSubscriptionActive: boolean): string {
  if (paidSubscriptionActive) return "У вас уже есть действующая подписка. Пробный период и trial-промокоды для неё недоступны.";
  if (!trial) return "Информация о пробном доступе пока недоступна.";
  const state = trial.state.toUpperCase();
  if (state === "ACTIVE" || state === "CLAIMED") {
    return `Пробный доступ уже активен${trialExpirySuffix(trial.expires_at)}.`;
  }
  if (["USED", "EXPIRED", "REDEEMED"].includes(state)) {
    return "Пробный период для этого аккаунта уже был использован.";
  }
  return trialReasonText(trial.reason);
}

function trialReasonText(reason: string | null): string {
  const normalized = (reason || "").trim().toUpperCase();
  if (["ACTIVE_SUBSCRIPTION", "PAID_SUBSCRIPTION", "SUBSCRIPTION_ACTIVE"].includes(normalized)) {
    return "У вас уже есть действующая подписка. Пробный период для неё недоступен.";
  }
  if (["ALREADY_USED", "ALREADY_CLAIMED", "TRIAL_USED"].includes(normalized)) {
    return "Пробный период для этого аккаунта уже был использован.";
  }
  if (["MANUAL_SUBSCRIPTION", "LEGACY_USER", "NOT_ELIGIBLE"].includes(normalized)) {
    return "Пробный доступ недоступен для этого типа аккаунта.";
  }
  if (["DISABLED", "OFFER_DISABLED", "UNAVAILABLE", "ELIGIBILITY_UNAVAILABLE"].includes(normalized)) {
    return "Пробное предложение сейчас недоступно.";
  }
  return "Пробный доступ и trial-промокоды сейчас недоступны для этого аккаунта.";
}

function trialExpirySuffix(value: string | null): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return ` до ${new Intl.DateTimeFormat("ru-RU", {
    day: "numeric",
    month: "long",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date)}`;
}

function TelegramRequired({ onAuthenticated }: { onAuthenticated: (session: TelegramSession) => void }) {
  return <>
    <p className="cabinetEyebrow">RES Connect</p>
    <h1>Войдите в кабинет</h1>
    <p>Первый вход выполняется через Telegram. После привязки email можно входить по одноразовому коду — без пароля.</p>
    <div className="cabinetLoginMethods">
      <TelegramOIDCLogin onAuthenticated={onAuthenticated} />
      <div className="cabinetLoginDivider"><span>или по привязанному email</span></div>
      <EmailLoginForm onAuthenticated={onAuthenticated} />
    </div>
  </>;
}

function TelegramOIDCLogin({ onAuthenticated }: { onAuthenticated: (session: TelegramSession) => void }) {
  const [status, setStatus] = useState<"idle" | "loading" | "error">(
    () => (takeTelegramOIDCError() ? "error" : "idle"),
  );
  const [useLegacyFallback, setUseLegacyFallback] = useState(false);

  if (useLegacyFallback) return <TelegramBotLogin onAuthenticated={onAuthenticated} />;

  async function beginLogin() {
    setStatus("loading");
    try {
      const login = await startTelegramOIDCLogin();
      window.location.assign(login.authorization_url);
    } catch (error) {
      if (error instanceof Error && error.message === "telegram_oidc_unavailable") {
        setUseLegacyFallback(true);
        return;
      }
      setStatus("error");
    }
  }

  return (
    <section className="cabinetTelegramBotLogin" aria-label="Вход через Telegram">
      <button className="cabinetTelegramLogin" type="button" onClick={() => void beginLogin()} disabled={status === "loading"}>
        <Send />
        <span>
          <b>{status === "loading" ? "Открываем Telegram…" : "Войти через Telegram"}</b>
          <small>Без перехода в бот и ручного подтверждения</small>
        </span>
        <ArrowRight />
      </button>
      {status === "loading" ? <p role="status">Перенаправляем в официальный вход Telegram…</p> : null}
      {status === "error" ? <p role="alert">Вход не завершён. Попробуйте ещё раз или выберите вход по email.</p> : null}
    </section>
  );
}

function TelegramBotLogin({ onAuthenticated }: { onAuthenticated: (session: TelegramSession) => void }) {
  const callbackRef = useRef(onAuthenticated);
  const [attempt, setAttempt] = useState(0);
  const [loginRequest, setLoginRequest] = useState<TelegramBrowserLoginRequest | null>(null);
  const [status, setStatus] = useState<"loading" | "waiting" | "authorizing" | "expired" | "error">("loading");

  useEffect(() => {
    callbackRef.current = onAuthenticated;
  }, [onAuthenticated]);

  useEffect(() => {
    let active = true;
    setLoginRequest(null);
    setStatus("loading");
    void startTelegramBrowserLogin()
      .then((request) => {
        if (!active) return;
        setLoginRequest(request);
        setStatus("waiting");
      })
      .catch(() => {
        if (active) setStatus("error");
      });
    return () => { active = false; };
  }, [attempt]);

  useEffect(() => {
    if (!loginRequest) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let inFlight = false;

    const poll = async () => {
      if (!active || inFlight) return;
      inFlight = true;
      try {
        const session = await pollTelegramBrowserLogin(loginRequest);
        if (!active) return;
        if (session) {
          setStatus("authorizing");
          callbackRef.current(session);
          return;
        }
        timer = setTimeout(poll, 2000);
      } catch (error) {
        if (!active) return;
        setStatus(error instanceof Error && error.message === "telegram_login_expired" ? "expired" : "error");
      } finally {
        inFlight = false;
      }
    };
    const pollOnReturn = () => {
      if (document.visibilityState === "visible") {
        if (timer) clearTimeout(timer);
        timer = null;
        void poll();
      }
    };
    timer = setTimeout(poll, 1200);
    document.addEventListener("visibilitychange", pollOnReturn);
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
      document.removeEventListener("visibilitychange", pollOnReturn);
    };
  }, [loginRequest]);

  return (
    <section className="cabinetTelegramBotLogin" aria-label="Вход через Telegram">
      {loginRequest ? (
        <a className="cabinetTelegramLogin" href={loginRequest.bot_url} target="_blank" rel="noreferrer">
          <Send /><span><b>Продолжить в Telegram</b><small>В боте нажмите «Да, войти»</small></span><ArrowRight />
        </a>
      ) : (
        <button className="cabinetTelegramLogin" type="button" disabled>
          <RefreshCw /><span><b>Готовим безопасный вход…</b><small>Одноразовая ссылка на 5 минут</small></span>
        </button>
      )}
      {status === "waiting" ? <p role="status">После подтверждения в боте кабинет откроется автоматически.</p> : null}
      {status === "authorizing" ? <p role="status">Вход подтверждён, открываем кабинет…</p> : null}
      {status === "expired" ? <p role="alert">Ссылка истекла. Создайте новую и повторите вход.</p> : null}
      {status === "error" ? <p role="alert">Не удалось подготовить вход через бота.</p> : null}
      {status === "expired" || status === "error" ? (
        <button className="cabinetTelegramRetry" type="button" onClick={() => setAttempt((value) => value + 1)}>
          Создать новую ссылку
        </button>
      ) : null}
    </section>
  );
}

function EmailLoginForm({ onAuthenticated }: { onAuthenticated: (session: TelegramSession) => void }) {
  const [email, setEmail] = useState("");
  const [requestId, setRequestId] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const response = await fetch("/api/v1/auth/email/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
      if (!response.ok) throw new Error(await responseDetail(response, "Не удалось отправить код."));
      const body = await response.json() as EmailStartResponse;
      if (typeof body.request_id !== "string") throw new Error("Некорректный ответ сервера.");
      setRequestId(body.request_id);
      setCode("");
      setMessage("Если email привязан, код уже отправлен.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Не удалось отправить код.");
    } finally { setBusy(false); }
  }

  async function verify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!requestId) return;
    setBusy(true);
    setMessage(null);
    try {
      const response = await fetch("/api/v1/auth/email/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ request_id: requestId, code }),
      });
      if (!response.ok) throw new Error(await responseDetail(response, "Не получилось войти."));
      const body = await response.json() as { access_token?: unknown };
      if (typeof body.access_token !== "string") throw new Error("Некорректный ответ сервера.");
      onAuthenticated(await authenticateEmailSession(body.access_token));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Не получилось войти.");
    } finally { setBusy(false); }
  }

  return <section className="cabinetEmail cabinetEmailLogin">
    {!requestId ? <form className="cabinetEmailForm" onSubmit={start}>
      <label htmlFor="cabinet-login-email">Email<input id="cabinet-login-email" type="email" autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} placeholder="you@example.com" required /></label>
      <button type="submit" disabled={busy}>{busy ? "Отправляем…" : "Получить код"}</button>
    </form> : <form className="cabinetEmailForm" onSubmit={verify}>
      <label htmlFor="cabinet-login-code">Код из письма<input id="cabinet-login-code" type="text" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} value={code} onChange={(event) => setCode(event.target.value.replace(/\D/g, ""))} placeholder="000000" required /></label>
      <div className="cabinetEmailActions"><button type="submit" disabled={busy || code.length !== 6}>{busy ? "Входим…" : "Войти"}</button><button type="button" className="cabinetEmailSecondary" onClick={() => { setRequestId(null); setCode(""); setMessage(null); }}>Другой email</button></div>
    </form>}
    {message ? <p className="cabinetEmailMessage" role="status">{message}</p> : null}
  </section>;
}

function normalizedStatus(value?: string) {
  const status = (value || "").toUpperCase();
  if (status === "ACTIVE" || status === "TRIAL") return { label: status === "TRIAL" ? "Пробный период" : "Активна", tone: "active" };
  if (status === "EXPIRED") return { label: "Истекла", tone: "expired" };
  if (status === "SUSPENDED") return { label: "Приостановлена", tone: "expired" };
  return { label: "Нет подписки", tone: "neutral" };
}

function subscriptionDaysLeft(value?: string | null): number | null {
  if (!value) return null;
  const difference = new Date(value).getTime() - Date.now();
  return Math.max(0, Math.ceil(difference / 86_400_000));
}

function formatDate(value?: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long", year: "numeric" }).format(date);
}

function formatExpiry(value?: string | null): string {
  return value ? `Действует до ${formatDate(value)}` : "Дата окончания не указана";
}

function formatBytes(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0 МБ";
  const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
  const index = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1);
  const amount = value / 1024 ** index;
  return `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: index > 2 ? 1 : 0 }).format(amount)} ${units[index]}`;
}

function formatLastActivity(value?: string | null): string {
  if (!value) return "Активности пока нет";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Активность недавно";
  return `Последняя активность ${new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(date)}`;
}

function firstName(value: string): string {
  return value.trim().split(/\s+/)[0] || "друг";
}

function initials(value: string): string {
  return value.trim().split(/\s+/).slice(0, 2).map((part) => part[0]?.toUpperCase()).join("") || "RC";
}

function dayWord(value: number): string {
  const mod10 = value % 10;
  const mod100 = value % 100;
  if (mod10 === 1 && mod100 !== 11) return "день";
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return "дня";
  return "дней";
}

function effectiveDeviceLimit(value?: number | null): number | null {
  if (value === undefined || value === null || !Number.isFinite(value)) return 2;
  return value <= 0 ? null : Math.floor(value);
}

function deviceUsage(count: number, limit: number | null): string {
  return `${count} / ${limit === null ? "∞" : limit}`;
}

function deviceAvailability(count: number, limit: number | null): string {
  if (limit === null) return "без ограничения подключений";
  const available = Math.max(0, limit - count);
  return available ? `ещё ${available} свободно` : "лимит подключений";
}

function isPaidSubscriptionActive(subscription: Subscription): boolean {
  if (
    subscription.access_type !== "PAID"
    || (subscription.status || "").trim().toUpperCase() !== "ACTIVE"
  ) return false;
  if (!subscription.expires_at) return true;
  const expiresAt = new Date(subscription.expires_at).getTime();
  return Number.isFinite(expiresAt) && expiresAt > Date.now();
}

function hasFutureSubscriptionExpiry(subscription: Subscription): boolean {
  if (!subscription.expires_at) return false;
  const expiresAt = new Date(subscription.expires_at).getTime();
  return Number.isFinite(expiresAt) && expiresAt > Date.now();
}

function shortChartLabel(value?: string): string {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value.slice(0, 8)
    : new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short" }).format(date);
}

async function copyText(value: string): Promise<void> {
  if (!value) return;
  await navigator.clipboard.writeText(value);
}
