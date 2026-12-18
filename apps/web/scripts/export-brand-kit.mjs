import { mkdir, readFile, writeFile, copyFile } from "node:fs/promises";
import { resolve } from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  Activity,
  ArrowRight,
  BarChart3,
  CheckCircle2,
  ChevronRight,
  CircleHelp,
  CircleUserRound,
  Clock3,
  CloudDownload,
  Copy,
  CreditCard,
  Headphones,
  Home,
  Laptop,
  Link2,
  Mail,
  RefreshCw,
  Router,
  Send,
  ShieldAlert,
  ShieldCheck,
  Smartphone,
  UserRound,
  Wifi,
} from "lucide-react";

const webRoot = resolve(import.meta.dirname, "..");
const repoRoot = resolve(webRoot, "..", "..");
const kitRoot = resolve(repoRoot, "docs", "brand-kit");
const panelRoot = resolve(kitRoot, "panel-original");
const logoRoot = resolve(kitRoot, "logo");
const limeRoot = resolve(kitRoot, "ui-icons", "lime");
const whiteRoot = resolve(kitRoot, "ui-icons", "white");

const icons = {
  activity: Activity,
  "arrow-right": ArrowRight,
  "bar-chart": BarChart3,
  "check-circle": CheckCircle2,
  "chevron-right": ChevronRight,
  help: CircleHelp,
  profile: CircleUserRound,
  clock: Clock3,
  download: CloudDownload,
  copy: Copy,
  payment: CreditCard,
  support: Headphones,
  home: Home,
  laptop: Laptop,
  link: Link2,
  email: Mail,
  refresh: RefreshCw,
  router: Router,
  telegram: Send,
  warning: ShieldAlert,
  security: ShieldCheck,
  smartphone: Smartphone,
  user: UserRound,
  connection: Wifi,
};

await Promise.all([logoRoot, limeRoot, whiteRoot].map((directory) => mkdir(directory, { recursive: true })));

for (const [name, Icon] of Object.entries(icons)) {
  for (const [variant, directory, color] of [
    ["lime", limeRoot, "#c9ff37"],
    ["white", whiteRoot, "#ffffff"],
  ]) {
    const body = renderToStaticMarkup(
      React.createElement(Icon, {
        xmlns: "http://www.w3.org/2000/svg",
        width: 256,
        height: 256,
        viewBox: "0 0 24 24",
        color,
        strokeWidth: 1.75,
        "aria-label": `RES Connect ${name} ${variant}`,
      }),
    );
    await writeFile(resolve(directory, `${name}.svg`), `${body}\n`, "utf8");
  }
}

await copyFile(resolve(panelRoot, "favicon.svg"), resolve(logoRoot, "res-connect-emblem.svg"));
await copyFile(resolve(panelRoot, "favicon-512x512.png"), resolve(logoRoot, "res-connect-avatar-512.png"));
await copyFile(resolve(panelRoot, "favicon-192x192.png"), resolve(logoRoot, "res-connect-avatar-192.png"));
await copyFile(resolve(panelRoot, "favicon-64x64.png"), resolve(logoRoot, "res-connect-avatar-64.png"));
await copyFile(resolve(webRoot, "node_modules", "lucide-react", "LICENSE"), resolve(kitRoot, "LUCIDE-LICENSE.txt"));

const transparentMark = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" role="img" aria-labelledby="title">
  <title id="title">RES Connect transparent mark</title>
  <g fill="none" stroke="#c9ff37" stroke-width="24" stroke-linecap="round">
    <path d="M43 69c64 0 117 53 117 117"/>
    <path d="M43 123c34 0 63 28 63 63"/>
    <path d="M96 43c64 0 117 53 117 117"/>
  </g>
</svg>
`;
await writeFile(resolve(logoRoot, "res-connect-mark-transparent.svg"), transparentMark, "utf8");

const readme = `# RES Connect brand kit

## Logo and avatars

- \`panel-original/\` — untouched files downloaded from the production subscription panel.
- \`logo/res-connect-emblem.svg\` — primary scalable emblem on a dark tile.
- \`logo/res-connect-mark-transparent.svg\` — transparent vector mark.
- \`logo/res-connect-avatar-512.png\` — recommended Telegram/social avatar.
- \`logo/res-connect-avatar-192.png\` and \`logo/res-connect-avatar-64.png\` — compact variants.

## Interface icons

- \`ui-icons/lime/\` — RES Connect accent colour \`#c9ff37\`.
- \`ui-icons/white/\` — white variants for dark backgrounds.

The interface icons are from Lucide and distributed under the included ISC licence.
`;
await writeFile(resolve(kitRoot, "README.md"), readme, "utf8");

const originalSvg = await readFile(resolve(panelRoot, "favicon.svg"), "utf8");
const websiteSvg = await readFile(resolve(webRoot, "public", "res-connect-logo.svg"), "utf8");
if (originalSvg !== websiteSvg) {
  throw new Error("The panel emblem and website emblem differ; brand kit export stopped.");
}

console.log(`Exported ${Object.keys(icons).length} icons in two colour variants to ${kitRoot}`);
