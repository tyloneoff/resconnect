import Link from "next/link";
import {
  ArrowRight,
  CalendarDays,
  Check,
  CircleHelp,
  CreditCard,
  Headphones,
  Laptop,
  MonitorSmartphone,
  Send,
  Smartphone,
  Tablet,
} from "lucide-react";
import { Brand } from "./brand";
import { SiteFooter } from "./site-footer";
import { BOT_URL, SUPPORT_URL } from "@/lib/public-config";

const plans = [
  { period: "3 дня", price: "59 ₽", note: "Короткий доступ", featured: false },
  { period: "30 дней", price: "239 ₽", note: "На каждый день", featured: true },
  { period: "3 месяца", price: "679 ₽", note: "Выгоднее надолго", featured: false },
] as const;

function TelegramButton({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return (
    <a className={`telegramButton ${className}`.trim()} href={BOT_URL} target="_blank" rel="noopener noreferrer">
      <Send aria-hidden="true" />
      <span>{children}</span>
      <ArrowRight className="buttonArrow" aria-hidden="true" />
    </a>
  );
}

function CheckoutButton({ className = "" }: { className?: string }) {
  const classes = `checkoutButton ${className}`.trim();

  return (
    <Link className={classes} href="/cabinet">
      <CreditCard aria-hidden="true" />
      <span>Личный кабинет и оплата</span>
      <ArrowRight className="buttonArrow" aria-hidden="true" />
    </Link>
  );
}

function ConnectionVisual() {
  return (
    <div className="connectionVisual" aria-label="Подключение ноутбука, телефона и планшета">
      <svg className="orbitField" viewBox="0 0 760 700" fill="none" aria-hidden="true">
        <ellipse cx="382" cy="348" rx="342" ry="164" />
        <ellipse cx="382" cy="348" rx="328" ry="216" transform="rotate(-27 382 348)" />
        <ellipse cx="382" cy="348" rx="322" ry="178" transform="rotate(34 382 348)" />
        <circle className="orbitDot orbitDotLime" cx="77" cy="274" r="7" />
        <circle className="orbitDot orbitDotLime" cx="675" cy="438" r="6" />
        <circle className="orbitDot orbitDotViolet" cx="180" cy="538" r="6" />
        <circle className="orbitDot orbitDotViolet" cx="656" cy="205" r="7" />
      </svg>

      <div className="connectionPanel">
        <div className="panelTopline">
          <Brand />
          <span className="connectionState"><i />Подключено</span>
        </div>

        <div className="signalHub" aria-hidden="true">
          <span className="signalRing signalRingOne" />
          <span className="signalRing signalRingTwo" />
          <span className="signalRing signalRingThree" />
          <span className="signalCore"><Send /></span>
        </div>

        <svg className="branchLines" viewBox="0 0 440 174" fill="none" aria-hidden="true">
          <path d="M220 2v57c0 32-20 48-53 48H73c-26 0-39 14-39 43" />
          <path d="M220 2v148" />
          <path d="M220 59c0 32 20 48 53 48h94c26 0 39 14 39 43" />
        </svg>

        <div className="panelDevices">
          <div><span><Laptop /></span><small>Ноутбук</small></div>
          <div><span><Smartphone /></span><small>Телефон</small></div>
          <div><span><Tablet /></span><small>Планшет</small></div>
        </div>
      </div>
    </div>
  );
}

function StepFlow() {
  return (
    <section className="stepsSection" id="how-it-works" aria-labelledby="steps-title">
      <div className="sectionLead">
        <h2 id="steps-title">Три шага до подключения</h2>
        <p>Оплатите на сайте или откройте Telegram — без отдельных паролей и сложных настроек.</p>
      </div>

      <div className="stepsFlow">
        <svg className="stepsPath" viewBox="0 0 1160 130" fill="none" aria-hidden="true">
          <path d="M56 82c153-80 263 78 438-2S766 91 1105 21" />
          <circle cx="326" cy="73" r="5" />
          <circle cx="745" cy="73" r="5" />
        </svg>
        <article className="stepItem">
          <strong>01</strong>
          <span className="stepIcon"><Send aria-hidden="true" /></span>
          <div><h3>Выберите способ</h3><p>Оплатите на сайте или откройте бота.</p></div>
        </article>
        <article className="stepItem">
          <strong>02</strong>
          <span className="stepIcon"><CalendarDays aria-hidden="true" /></span>
          <div><h3>Выберите срок</h3><p>Цена и условия видны до оплаты.</p></div>
        </article>
        <article className="stepItem">
          <strong>03</strong>
          <span className="stepIcon"><MonitorSmartphone aria-hidden="true" /></span>
          <div><h3>Подключите устройства</h3><p>Инструкции и ссылка остаются под рукой.</p></div>
        </article>
      </div>
    </section>
  );
}

function DeviceShowcase() {
  const devices = [
    { label: "Ноутбук", className: "showcaseLaptop", Icon: Laptop },
    { label: "Телефон", className: "showcasePhone", Icon: Smartphone },
    { label: "Планшет", className: "showcaseTablet", Icon: Tablet },
  ];

  return (
    <section className="deviceSection" aria-labelledby="devices-title">
      <div className="deviceCopy">
        <h2 id="devices-title">Один сервис — на привычных устройствах</h2>
        <p>Ноутбук, телефон и планшет подключаются по одной понятной инструкции.</p>
        <TelegramButton>Открыть в Telegram</TelegramButton>
      </div>
      <div className="deviceLineup" aria-hidden="true">
        <svg viewBox="0 0 760 230" fill="none">
          <path d="M24 114c125-84 219 74 351-4s222-7 360 49" />
          <circle cx="168" cy="82" r="5" />
          <circle className="violet" cx="584" cy="129" r="5" />
        </svg>
        {devices.map(({ label, className, Icon }) => (
          <div className={`showcaseDevice ${className}`} key={label}>
            <div className="deviceScreen"><span><Send /></span><Icon className="deviceWatermark" /></div>
            <small>{label}</small>
          </div>
        ))}
      </div>
    </section>
  );
}

function Pricing() {
  return (
    <section className="pricingSection" id="tariffs" aria-labelledby="pricing-title">
      <div className="sectionLead">
        <h2 id="pricing-title">Выберите свой срок</h2>
        <p>В каждом тарифе включены 2 устройства.</p>
      </div>

      <div className="pricingGrid">
        {plans.map((plan) => (
          <article className={`priceCard${plan.featured ? " isFeatured" : ""}`} key={plan.period}>
            <span className="priceIcon"><CalendarDays aria-hidden="true" /></span>
            <div className="priceInfo">
              <h3>{plan.period}</h3>
              <strong>{plan.price}</strong>
              <p>{plan.note}</p>
            </div>
            <div className="priceActions">
              <CheckoutButton className="priceCheckout" />
              <a className="priceTelegram" href={BOT_URL} target="_blank" rel="noopener noreferrer" aria-label={`Выбрать тариф ${plan.period} в Telegram`}>
                <Send aria-hidden="true" /><span>В Telegram</span><ArrowRight aria-hidden="true" />
              </a>
            </div>
          </article>
        ))}
      </div>

      <div className="extraDevice">
        <span aria-hidden="true" />
        <p>Дополнительное устройство — <strong>49 ₽</strong></p>
      </div>
    </section>
  );
}

export function LandingPage() {
  return (
    <div className="landingPage">
      <header className="siteHeader">
        <div className="siteHeaderInner">
          <Link className="headerBrand" href="/" aria-label="RES Connect — на главную"><Brand /></Link>
          <nav className="headerNav" aria-label="Основная навигация">
            <a href="#how-it-works">Как подключиться</a>
            <a href="#tariffs">Тарифы</a>
            <Link href="/cabinet">Личный кабинет</Link>
            <Link href="/help">Помощь</Link>
          </nav>
          <a className="headerTelegram" href={BOT_URL} target="_blank" rel="noopener noreferrer">
            <Send aria-hidden="true" />
            <span className="headerTelegramWide">Открыть в Telegram</span>
            <span className="headerTelegramShort">Открыть</span>
          </a>
        </div>
      </header>

      <main>
        <section className="heroSection" aria-labelledby="hero-title">
          <div className="heroCopy">
            <h1 id="hero-title">Защищённое подключение <span>без лишних шагов</span></h1>
            <p>Оплата, продление и подключение устройств — в одном понятном интерфейсе.</p>
            <div className="heroActions">
              <CheckoutButton />
              <TelegramButton>Открыть в Telegram</TelegramButton>
            </div>
            <div className="includedLine"><span><Check aria-hidden="true" /></span>2 устройства включены в каждый тариф</div>
          </div>
          <ConnectionVisual />
        </section>

        <StepFlow />
        <DeviceShowcase />
        <Pricing />

        <section className="supportBand" aria-labelledby="support-title">
          <span className="supportIcon"><CircleHelp aria-hidden="true" /></span>
          <div className="supportCopy">
            <h2 id="support-title">Если что-то не получается</h2>
            <p>Инструкции и ответы собраны в центре помощи. Для живого ответа напишите поддержке.</p>
          </div>
          <div className="supportActions">
            <Link className="supportHelp" href="/help">Открыть помощь <ArrowRight aria-hidden="true" /></Link>
            <a className="supportChat" href={SUPPORT_URL} target="_blank" rel="noopener noreferrer"><Headphones aria-hidden="true" /> Написать поддержке <ArrowRight aria-hidden="true" /></a>
          </div>
        </section>
      </main>

      <SiteFooter />
    </div>
  );
}
