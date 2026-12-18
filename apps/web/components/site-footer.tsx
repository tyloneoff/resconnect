import Link from "next/link";
import { Brand } from "./brand";
import { BOT_URL, SUPPORT_URL } from "@/lib/public-config";

export function SiteFooter() {
  return (
    <footer className="siteFooter">
      <div className="siteFooterInner">
        <Link className="footerBrand" href="/" aria-label="RES Connect — на главную">
          <Brand />
        </Link>

        <nav className="footerNav" aria-label="Навигация в подвале">
          <Link href="/">Главная</Link>
          <Link href="/#tariffs">Тарифы</Link>
          <Link href="/help">Помощь</Link>
          <Link href="/legal/privacy">Политика конфиденциальности</Link>
          <Link href="/legal/terms">Пользовательское соглашение</Link>
        </nav>

        <div className="footerActions">
          <a href={BOT_URL} target="_blank" rel="noopener noreferrer">Открыть Telegram</a>
          <a href={SUPPORT_URL} target="_blank" rel="noopener noreferrer">Поддержка</a>
        </div>
      </div>
      <div className="footerMeta">
        <span>© 2026 RES Connect</span>
        <span>Оплата, подключение и управление устройствами — удобным способом.</span>
      </div>
    </footer>
  );
}
