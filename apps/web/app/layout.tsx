import type { Metadata, Viewport } from "next";
import Script from "next/script";
import "./globals.css";

export const metadata: Metadata = {
  title: "RES Connect — защищённое подключение",
  description: "Оплата, подключение устройств и управление подпиской на сайте или в Telegram.",
};

export const viewport: Viewport = {
  colorScheme: "dark",
  themeColor: "#080a0d",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="ru">
      <body>
        {children}
        <Script src="https://telegram.org/js/telegram-web-app.js" strategy="afterInteractive" />
      </body>
    </html>
  );
}
