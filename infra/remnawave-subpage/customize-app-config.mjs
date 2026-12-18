import { readFile, writeFile } from "node:fs/promises";

const configPath = process.argv[2] ?? "/opt/app/frontend/assets/app-config.json";
const document = JSON.parse(await readFile(configPath, "utf8"));

const allowedByPlatform = {
  ios: ["happ", "karing", "shadowrocket", "clash-mi"],
  android: ["happ", "flclashx"],
  linux: ["flclashx", "koala-clash", "prizrak-box"],
  macos: ["happ", "karing", "koala-clash", "flclashx", "prizrak-box"],
  windows: ["happ", "flclashx", "koala-clash", "prizrak-box"],
  androidTV: ["happ", "flclashx"],
  appleTV: ["happ", "karing", "shadowrocket"],
};

const localized = (ru, en) => ({ ru, en, fa: en, fr: en, zh: en });

const runtimeLocalized = (ru, en) => ({ ru, en });
const runtimeApp = ({ name, svgIconKey, storeUrl, scheme, hwidNote = false }) => ({
  name,
  featured: false,
  svgIconKey,
  blocks: [
    {
      title: runtimeLocalized("Установка приложения", "App Installation"),
      description: runtimeLocalized(
        "Откройте App Store и установите приложение.",
        "Open the App Store and install the application.",
      ),
      buttons: [{
        link: storeUrl,
        text: runtimeLocalized("Открыть в App Store", "Open in App Store"),
        type: "external",
        svgIconKey: "ExternalLink",
      }],
      svgIconKey: "DownloadIcon",
      svgIconColor: "cyan",
    },
    {
      title: runtimeLocalized("Добавление подписки", "Add Subscription"),
      description: runtimeLocalized(
        hwidNote
          ? "Нажмите кнопку ниже. После добавления подписки включите HWID в её настройках."
          : "Нажмите кнопку ниже — приложение откроется и добавит подписку с поддержкой HWID.",
        hwidNote
          ? "Click below, then enable HWID in the subscription settings after import."
          : "Click below. The app will open and add the subscription with HWID support.",
      ),
      buttons: [{
        link: `${scheme}{{SUBSCRIPTION_LINK}}`,
        text: runtimeLocalized("Добавить подписку", "Add Subscription"),
        type: "subscriptionLink",
        svgIconKey: "Plus",
      }],
      svgIconKey: "CloudDownload",
      svgIconColor: "cyan",
    },
    {
      title: runtimeLocalized("Подключение и использование", "Connect and use"),
      description: runtimeLocalized(
        "Выберите профиль RES Connect, разрешите подключение и нажмите кнопку запуска.",
        "Select the RES Connect profile, allow the connection, and tap the connect button.",
      ),
      buttons: [],
      svgIconKey: "Check",
      svgIconColor: "teal",
    },
  ],
});
const karing = {
  id: "karing",
  name: "Karing",
  isFeatured: false,
  urlScheme: "karing://install-config?hwid=true&name=RES%20Connect&url=",
  installationStep: {
    buttons: [{
      buttonLink: "https://apps.apple.com/us/app/karing/id6472431552",
      buttonText: localized("Открыть в App Store", "Open in App Store"),
    }],
    description: localized(
      "Установите Karing из App Store. При первом запуске разрешите добавление VPN-конфигурации.",
      "Install Karing from the App Store and allow it to add a VPN configuration on first launch.",
    ),
  },
  addSubscriptionStep: {
    description: localized(
      "Нажмите кнопку ниже — Karing откроется, добавит подписку и включит передачу HWID для учёта устройства.",
      "Click the button below. Karing will add the subscription and enable HWID device tracking.",
    ),
  },
  connectAndUseStep: {
    description: localized(
      "Выберите добавленный профиль RES Connect, разрешите VPN-подключение и нажмите кнопку запуска.",
      "Select the RES Connect profile, allow the VPN connection, and tap the connect button.",
    ),
  },
};

const isBuilderRuntimeConfig = !Array.isArray(document.platforms.ios);

if (isBuilderRuntimeConfig) {
  const originalAppsByPlatform = Object.fromEntries(
    Object.entries(document.platforms).map(([platform, config]) => [
      platform,
      new Map((config.apps ?? []).map((app) => [app.name.replace(" ★", "").toLowerCase(), app])),
    ]),
  );
  const existingApps = Object.values(document.platforms)
    .flatMap((platform) => platform.apps ?? []);
  const catalog = new Map(existingApps.map((app) => [app.name.replace(" ★", "").toLowerCase(), app]));
  catalog.set("karing", runtimeApp({
    name: "Karing",
    svgIconKey: "Karing",
    storeUrl: "https://apps.apple.com/us/app/karing/id6472431552",
    scheme: "karing://install-config?hwid=true&name=RES%20Connect&url=",
  }));
  catalog.set("clash mi", runtimeApp({
    name: "Clash Mi",
    svgIconKey: "ClashMi",
    storeUrl: "https://apps.apple.com/us/app/clash-mi/id6744321968",
    scheme: "clash://install-config?overwrite=no&name=RES%20Connect&url=",
    hwidNote: true,
  }));

  const allowedNames = {
    ios: ["happ", "karing", "shadowrocket", "clash mi"],
    android: ["happ", "flclashx"],
    linux: ["flclashx", "koala clash", "prizrak-box"],
    macos: ["happ", "karing", "koala clash", "flclashx", "prizrak-box"],
    windows: ["happ", "flclashx", "koala clash", "prizrak-box"],
    androidTV: ["happ", "flclashx"],
    appleTV: ["happ", "karing", "shadowrocket"],
  };

  for (const [platform, names] of Object.entries(allowedNames)) {
    document.platforms[platform].apps = names
      .map((name) => structuredClone(originalAppsByPlatform[platform].get(name) ?? catalog.get(name)))
      .filter(Boolean)
      .map((app) => {
        if (app.name.replace(" ★", "").toLowerCase() === "happ") {
          app.name = "Happ ★";
          app.featured = true;
        }
        if (["shadowrocket", "clash mi"].includes(app.name.toLowerCase())) {
          const addBlock = app.blocks.find((block) => block.svgIconKey === "CloudDownload");
          if (addBlock && !addBlock.description.ru.includes("HWID")) {
            addBlock.description.ru = `${addBlock.description.ru} После импорта включите HWID в настройках подписки.`;
            addBlock.description.en = `${addBlock.description.en} Enable HWID in the subscription settings after import.`;
          }
        }
        return app;
      });
  }

  document.brandingSettings = {
    title: "RES Connect",
    logoUrl: "https://vpn.example.com/res-connect-logo.svg",
    supportUrl: "https://t.me/example_support_bot",
  };
} else {
  for (const [platform, allowedIds] of Object.entries(allowedByPlatform)) {
    const apps = document.platforms[platform] ?? [];
    if (["ios", "macos", "appleTV"].includes(platform) && !apps.some((app) => app.id === "karing")) {
      apps.push(structuredClone(karing));
    }
    document.platforms[platform] = allowedIds
      .map((id) => apps.find((app) => app.id === id))
      .filter(Boolean)
      .map((app) => {
        if (app.id === "happ") {
          app.name = "Happ ★";
          app.isFeatured = true;
        }
        if (["shadowrocket", "clash-mi"].includes(app.id)) {
          app.addSubscriptionStep.description.ru = `${app.addSubscriptionStep.description.ru} После импорта включите HWID в настройках подписки.`;
          app.addSubscriptionStep.description.en = `${app.addSubscriptionStep.description.en} Enable HWID in the subscription settings after import.`;
        }
        return app;
      });
  }

  document.config.branding = {
    name: "RES Connect",
    logoUrl: "",
    supportUrl: "https://t.me/example_support_bot",
  };
}

await writeFile(configPath, `${JSON.stringify(document, null, 2)}\n`, "utf8");
