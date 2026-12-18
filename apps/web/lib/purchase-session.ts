export const PURCHASE_SESSION_KEY = "res_connect_purchase_v1";

export const PURCHASE_SESSION_TTL_MS = 24 * 60 * 60 * 1000;

const PURCHASE_TOKEN_PATTERN = /^[A-Za-z0-9_-]{40,128}$/;

type StoredPurchase = {
  token: string;
  createdAt: number;
};

export type PurchaseSession = Readonly<StoredPurchase>;

/**
 * Prefer origin-wide storage so the provider can return in a new tab.  The
 * token is random, scoped to this origin, and is discarded within 24 hours.
 */
export function purchaseStorage(): Storage {
  try {
    const storage = window.localStorage;
    storage.getItem(PURCHASE_SESSION_KEY);
    return storage;
  } catch {
    return window.sessionStorage;
  }
}

export function isPurchaseToken(value: unknown): value is string {
  return typeof value === "string" && PURCHASE_TOKEN_PATTERN.test(value);
}

export function storePurchaseSession(
  storage: Storage,
  token: string,
  now = Date.now(),
): PurchaseSession {
  if (!isPurchaseToken(token) || !Number.isSafeInteger(now) || now <= 0) {
    throw new Error("Invalid purchase session");
  }

  const session = { token, createdAt: now } satisfies StoredPurchase;
  storage.setItem(PURCHASE_SESSION_KEY, JSON.stringify(session));
  return session;
}

export function readPurchaseSession(
  storage: Storage,
  now = Date.now(),
): PurchaseSession | null {
  const raw = storage.getItem(PURCHASE_SESSION_KEY);
  if (!raw) {
    return null;
  }

  try {
    const value: unknown = JSON.parse(raw);
    if (!isStoredPurchase(value) || isExpired(value, now)) {
      storage.removeItem(PURCHASE_SESSION_KEY);
      return null;
    }
    return value;
  } catch {
    storage.removeItem(PURCHASE_SESSION_KEY);
    return null;
  }
}

export function clearPurchaseSession(storage: Storage): void {
  storage.removeItem(PURCHASE_SESSION_KEY);
}

function isStoredPurchase(value: unknown): value is StoredPurchase {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as Partial<StoredPurchase>;
  return (
    isPurchaseToken(candidate.token) &&
    typeof candidate.createdAt === "number" &&
    Number.isSafeInteger(candidate.createdAt) &&
    candidate.createdAt > 0
  );
}

function isExpired(session: StoredPurchase, now: number): boolean {
  return (
    !Number.isSafeInteger(now) ||
    now < session.createdAt ||
    now - session.createdAt >= PURCHASE_SESSION_TTL_MS
  );
}
