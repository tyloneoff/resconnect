import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

export const SUPPORT_URL = "https://t.me/example_support_bot";
export const HAPP_ANNOUNCE = "Если подписка не работает, нажмите «Обновить» ⟳. Если не помогло — откройте помощь. При истёкшей подписке войдите на сайт по email и продлите её.";
export const EXPECTED_CUSTOM_REMARKS = Object.freeze({
  expiredUsers: Object.freeze(["⌛ Срок подписки истёк", "Поддержка: t.me/example_support_bot"]),
  limitedUsers: Object.freeze(["🚧 Лимит подписки исчерпан", "Поддержка: t.me/example_support_bot"]),
  disabledUsers: Object.freeze(["🚫 Подписка отключена", "Поддержка: t.me/example_support_bot"]),
  emptyHosts: Object.freeze(["Серверы временно недоступны", "Обновите подписку", "Поддержка: t.me/example_support_bot"]),
  HWIDMaxDevicesExceeded: Object.freeze(["Достигнут лимит устройств", "Поддержка: t.me/example_support_bot"]),
  HWIDNotSupported: Object.freeze(["Приложение не поддерживает учёт устройств", "Поддержка: t.me/example_support_bot"]),
});

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function cloneExpectedRemarks() {
  return Object.fromEntries(
    Object.entries(EXPECTED_CUSTOM_REMARKS).map(([key, lines]) => [key, [...lines]]),
  );
}

export function buildDesiredSettings(current) {
  if (!isRecord(current) || typeof current.uuid !== "string" || !current.uuid.trim()) {
    throw new Error("Subscription settings response does not contain uuid");
  }
  if (HAPP_ANNOUNCE.length > 200) {
    throw new Error("HAPP announcement exceeds the 200 character limit");
  }

  const common = {
    uuid: current.uuid,
    isShowCustomRemarks: true,
    customRemarks: {
      ...(isRecord(current.customRemarks) ? current.customRemarks : {}),
      ...cloneExpectedRemarks(),
    },
  };

  if (Object.hasOwn(current, "supportLink")) {
    return {
      variant: "legacy",
      desired: {
        ...common,
        supportLink: SUPPORT_URL,
        happAnnounce: HAPP_ANNOUNCE,
      },
    };
  }

  return {
    variant: "modern",
    desired: {
      ...common,
      customResponseHeaders: {
        ...(isRecord(current.customResponseHeaders) ? current.customResponseHeaders : {}),
        "support-url": SUPPORT_URL,
      },
    },
  };
}

function assertExactStringArray(actual, expected, label) {
  if (
    !Array.isArray(actual)
    || actual.length !== expected.length
    || actual.some((value, index) => typeof value !== "string" || value !== expected[index])
  ) {
    throw new Error(`Subscription settings verification failed for ${label}`);
  }
}

export function assertUpdatedSettings(updated, variant) {
  if (!isRecord(updated)) {
    throw new Error("Subscription settings update returned an invalid response");
  }
  if (updated.isShowCustomRemarks !== true) {
    throw new Error("Subscription settings verification failed: custom remarks are not visible");
  }
  if (!isRecord(updated.customRemarks)) {
    throw new Error("Subscription settings verification failed: customRemarks is missing");
  }
  for (const [key, expected] of Object.entries(EXPECTED_CUSTOM_REMARKS)) {
    assertExactStringArray(updated.customRemarks[key], expected, `customRemarks.${key}`);
  }

  if (variant === "legacy") {
    if (updated.supportLink !== SUPPORT_URL) {
      throw new Error("Subscription settings verification failed for supportLink");
    }
    if (updated.happAnnounce !== HAPP_ANNOUNCE) {
      throw new Error("Subscription settings verification failed for happAnnounce");
    }
  } else if (variant === "modern") {
    if (
      !isRecord(updated.customResponseHeaders)
      || updated.customResponseHeaders["support-url"] !== SUPPORT_URL
    ) {
      throw new Error("Subscription settings verification failed for customResponseHeaders.support-url");
    }
  } else {
    throw new Error(`Unknown subscription settings variant: ${variant}`);
  }

  return updated;
}

function unwrapResponse(payload) {
  return payload?.response ?? payload;
}

export async function main() {
  const panelUrl = process.env.REMNAWAVE_PANEL_URL?.replace(/\/$/, "");
  const token = process.env.REMNAWAVE_ADMIN_JWT;

  if (!panelUrl || !token) {
    throw new Error("REMNAWAVE_PANEL_URL and REMNAWAVE_ADMIN_JWT are required");
  }

  const headers = {
    Authorization: `Bearer ${token}`,
    "Content-Type": "application/json",
  };
  const currentResponse = await fetch(`${panelUrl}/api/subscription-settings`, { headers });
  if (!currentResponse.ok) {
    throw new Error(`Cannot read subscription settings: HTTP ${currentResponse.status}`);
  }

  const current = unwrapResponse(await currentResponse.json());
  const { desired, variant } = buildDesiredSettings(current);
  const updateResponse = await fetch(`${panelUrl}/api/subscription-settings`, {
    method: "PATCH",
    headers,
    body: JSON.stringify(desired),
  });
  if (!updateResponse.ok) {
    const details = await updateResponse.text();
    throw new Error(`Cannot update subscription settings: HTTP ${updateResponse.status}: ${details.slice(0, 500)}`);
  }

  const updated = assertUpdatedSettings(
    unwrapResponse(await updateResponse.json()),
    variant,
  );
  console.log(JSON.stringify({
    variant,
    uuid: updated.uuid,
    isShowCustomRemarks: updated.isShowCustomRemarks,
    supportUrl: variant === "legacy"
      ? updated.supportLink
      : updated.customResponseHeaders["support-url"],
    happAnnounce: variant === "legacy" ? updated.happAnnounce : undefined,
    customRemarks: updated.customRemarks,
    updatedAt: updated.updatedAt,
  }, null, 2));
}

const isDirectRun = process.argv[1]
  && import.meta.url === pathToFileURL(resolve(process.argv[1])).href;
if (isDirectRun) {
  await main();
}
