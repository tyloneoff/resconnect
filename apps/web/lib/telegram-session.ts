"use client";

export type TelegramSession = {
  accessToken: string;
  checkoutToken: string | null;
  cabinetAuthorized: boolean;
  checkoutAuthorized: boolean;
  checkoutBlockReason: string | null;
  user: {
    telegram_id: number | null;
    display_name: string;
    email: string | null;
    telegram_photo_url: string | null;
    segment: string | null;
  };
};

export type TelegramBrowserLoginRequest = {
  request_id: string;
  poll_secret: string;
  bot_url: string;
  expires_in: number;
};

export type TelegramOIDCLoginRequest = {
  authorization_url: string;
  expires_in: number;
};

type TelegramWebApp = { initData?: string; ready?: () => void; expand?: () => void };

declare global {
  interface Window {
    Telegram?: { WebApp?: TelegramWebApp };
  }
}

const BROWSER_SESSION_KEY = "res-connect-browser-session";

function parseSession(value: unknown): TelegramSession | null {
  if (!value || typeof value !== "object") return null;

  // The FastAPI response deliberately uses Python's snake_case field names.
  // Convert it at this boundary so React components always use one stable API.
  const candidate = value as {
    access_token?: unknown;
    checkout_token?: unknown;
    cabinet_authorized?: unknown;
    checkout_authorized?: unknown;
    checkout_block_reason?: unknown;
    user?: unknown;
  };
  const user = candidate.user as Partial<TelegramSession["user"]> | null;
  if (
    typeof candidate.access_token !== "string"
    || typeof candidate.checkout_authorized !== "boolean"
    || !user
    || typeof user.display_name !== "string"
  ) return null;

  return {
    accessToken: candidate.access_token,
    checkoutToken: typeof candidate.checkout_token === "string" ? candidate.checkout_token : null,
    cabinetAuthorized:
      typeof candidate.cabinet_authorized === "boolean"
        ? candidate.cabinet_authorized
        : candidate.checkout_authorized,
    checkoutAuthorized: candidate.checkout_authorized,
    checkoutBlockReason:
      typeof candidate.checkout_block_reason === "string"
        ? candidate.checkout_block_reason
        : null,
    user: {
      telegram_id: typeof user.telegram_id === "number" ? user.telegram_id : null,
      display_name: user.display_name,
      email: typeof user.email === "string" ? user.email : null,
      telegram_photo_url:
        typeof user.telegram_photo_url === "string"
          ? user.telegram_photo_url
          : null,
      segment: typeof user.segment === "string" ? user.segment : null,
    },
  };
}

export async function authenticateTelegramMiniApp(): Promise<TelegramSession> {
  const webApp = await waitForTelegramWebApp();
  webApp?.ready?.();
  webApp?.expand?.();
  const initData = webApp?.initData?.trim();
  if (!initData) {
    const browserSession = await authenticateBrowserSession();
    if (browserSession) return browserSession;
    throw new Error("telegram_required");
  }

  const response = await fetch("/api/v1/auth/telegram", {
    method: "POST",
    cache: "no-store",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ init_data: initData }),
  });
  if (!response.ok) throw new Error("telegram_auth_failed");

  const value: unknown = await response.json();
  const session = parseSession(value);
  if (!session) throw new Error("telegram_auth_failed");
  persistBrowserSession(session.accessToken);
  return session;
}

export async function startTelegramBrowserLogin(): Promise<TelegramBrowserLoginRequest> {
  const response = await fetch("/api/v1/auth/telegram/start", {
    method: "POST",
    cache: "no-store",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error("telegram_auth_failed");

  const value = await response.json() as Partial<TelegramBrowserLoginRequest>;
  if (
    typeof value.request_id !== "string"
    || typeof value.poll_secret !== "string"
    || typeof value.bot_url !== "string"
    || typeof value.expires_in !== "number"
  ) throw new Error("telegram_auth_failed");
  return value as TelegramBrowserLoginRequest;
}

export async function startTelegramOIDCLogin(): Promise<TelegramOIDCLoginRequest> {
  const response = await fetch("/api/v1/auth/telegram/oidc/start", {
    method: "POST",
    cache: "no-store",
    headers: { Accept: "application/json" },
  });
  if (response.status === 503) throw new Error("telegram_oidc_unavailable");
  if (!response.ok) throw new Error("telegram_oidc_failed");
  const value = await response.json() as Partial<TelegramOIDCLoginRequest>;
  if (
    typeof value.authorization_url !== "string"
    || !value.authorization_url.startsWith("https://oauth.telegram.org/")
    || typeof value.expires_in !== "number"
  ) throw new Error("telegram_oidc_failed");
  return value as TelegramOIDCLoginRequest;
}

export async function consumeTelegramOIDCLogin(handoff: string): Promise<TelegramSession> {
  const response = await fetch("/api/v1/auth/telegram/oidc/consume", {
    method: "POST",
    cache: "no-store",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ handoff }),
  });
  if (response.status === 410) throw new Error("telegram_login_expired");
  if (!response.ok) throw new Error("telegram_oidc_failed");
  const session = parseSession(await response.json() as unknown);
  if (!session) throw new Error("telegram_oidc_failed");
  persistBrowserSession(session.accessToken);
  return session;
}

export async function pollTelegramBrowserLogin(
  loginRequest: TelegramBrowserLoginRequest,
): Promise<TelegramSession | null> {
  const response = await fetch(
    `/api/v1/auth/telegram/status/${encodeURIComponent(loginRequest.request_id)}`,
    {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ poll_secret: loginRequest.poll_secret }),
    },
  );
  if (response.status === 202) return null;
  if (response.status === 410) throw new Error("telegram_login_expired");
  if (!response.ok) throw new Error("telegram_auth_failed");

  const session = parseSession(await response.json() as unknown);
  if (!session) throw new Error("telegram_auth_failed");
  persistBrowserSession(session.accessToken);
  return session;
}

export async function authenticateEmailSession(accessToken: string): Promise<TelegramSession> {
  const session = await fetchBrowserSession(accessToken);
  persistBrowserSession(accessToken);
  return session;
}

export async function logoutSession(session: TelegramSession): Promise<void> {
  try {
    await fetch("/api/v1/auth/logout", {
      method: "POST",
      cache: "no-store",
      headers: {
        Authorization: `Bearer ${session.accessToken}`,
        Accept: "application/json",
      },
    });
  } finally {
    try { window.sessionStorage.removeItem(BROWSER_SESSION_KEY); } catch {}
  }
}

function persistBrowserSession(accessToken: string): void {
  try { window.sessionStorage.setItem(BROWSER_SESSION_KEY, accessToken); } catch {}
}

async function authenticateBrowserSession(): Promise<TelegramSession | null> {
  const oidcHandoff = takeTelegramOIDCHandoff();
  if (oidcHandoff) {
    try {
      return await consumeTelegramOIDCLogin(oidcHandoff);
    } catch {
      return null;
    }
  }
  const token = readBrowserSession();
  if (!token) return null;
  try {
    return await authenticateEmailSession(token);
  } catch {
    try { window.sessionStorage.removeItem(BROWSER_SESSION_KEY); } catch {}
    return null;
  }
}

async function fetchBrowserSession(accessToken: string): Promise<TelegramSession> {
  const response = await fetch("/api/v1/auth/session", {
    cache: "no-store",
    headers: { Authorization: `Bearer ${accessToken}`, Accept: "application/json" },
  });
  if (!response.ok) throw new Error("email_auth_failed");
  const session = parseSession(await response.json() as unknown);
  if (!session) throw new Error("email_auth_failed");
  return session;
}

function readBrowserSession(): string | null {
  try {
    const value = window.sessionStorage.getItem(BROWSER_SESSION_KEY);
    return value?.trim() || null;
  } catch { return null; }
}

export function takeTelegramOIDCError(): string | null {
  return takeHashValue("telegram_oidc_error");
}

function takeTelegramOIDCHandoff(): string | null {
  return takeHashValue("telegram_oidc");
}

function takeHashValue(name: string): string | null {
  const hash = new URLSearchParams(window.location.hash.slice(1));
  const value = hash.get(name);
  if (!value) return null;
  window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
  return value;
}

async function waitForTelegramWebApp(): Promise<TelegramWebApp | undefined> {
  // Next hydrates before the deferred Telegram bridge can finish loading.
  // A short bounded wait prevents a valid Mini App from being mistaken for a
  // regular browser tab on its first render.
  for (let attempt = 0; attempt < 10; attempt += 1) {
    const webApp = window.Telegram?.WebApp;
    if (webApp?.initData?.trim()) return webApp;
    await new Promise<void>((resolve) => window.setTimeout(resolve, 100));
  }
  return window.Telegram?.WebApp;
}
