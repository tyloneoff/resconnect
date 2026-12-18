import Link from "next/link";
import type { ReactNode } from "react";
import { Brand } from "./brand";

export function LegalDocument({ title, version, children }: { title: string; version: string; children: ReactNode }) {
  return (
    <div className="legalPage">
      <header className="legalHeader">
        <Link href="/" aria-label="На главную"><Brand /></Link>
        <Link href="/">На главную</Link>
      </header>
      <main className="legalDocument">
        <p className="legalEyebrow">«RES Connect» · редакция от {version}</p>
        <h1>{title}</h1>
        <div className="legalNotice">Документ действует для сайта, Telegram-бота и веб-кабинета «RES Connect».</div>
        {children}
      </main>
    </div>
  );
}

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section><h2>{title}</h2>{children}</section>;
}
