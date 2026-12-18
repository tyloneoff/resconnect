import type { Metadata } from "next";
import Link from "next/link";
import { ArrowLeft, ArrowRight, CircleHelp, CreditCard, Headphones, MonitorSmartphone, RefreshCw, UserRound } from "lucide-react";
import { Brand } from "@/components/brand";
import { SiteFooter } from "@/components/site-footer";
import { SUPPORT_URL } from "@/lib/public-config";

export const metadata: Metadata = {
  title: "Помощь — RES Connect",
  description: "Короткие инструкции по подключению, продлению и устройствам RES Connect.",
};

const faq = [
  {
    question: "Сколько стоит подписка?",
    answer: "3 дня стоят 59 ₽, 30 дней — 239 ₽, 3 месяца — 679 ₽. В каждый тариф включены 2 устройства, дополнительное устройство стоит 49 ₽.",
  },
  {
    question: "Где найти инструкцию для устройства?",
    answer: "Откройте личный кабинет, перейдите в «Устройства» и нажмите «Подключить новое устройство». Откроется ваша персональная страница подписки с актуальными вариантами подключения.",
  },
  {
    question: "Как продлить подписку?",
    answer: "Нажмите «Купить или продлить» в личном кабинете либо откройте страницу оплаты на сайте. Выберите срок и завершите оплату — возвращаться в Telegram для покупки не нужно.",
  },
  {
    question: "Можно подключить больше двух устройств?",
    answer: "Да. Когда лимит будет достигнут, в разделе «Устройства» появится кнопка доплаты, если функция уже доступна. Каждое дополнительное устройство стоит 49 ₽, срок подписки при этом не меняется.",
  },
  {
    question: "Оплата прошла, а срок не обновился",
    answer: "Подождите несколько секунд и обновите личный кабинет. Если статус не изменился, не повторяйте оплату и отправьте сообщение поддержке — специалисты проверят платёж.",
  },
];

export default function HelpPage() {
  return (
    <div className="helpPage">
      <header className="helpHeader">
        <Link className="helpBrand" href="/" aria-label="RES Connect — на главную"><Brand /></Link>
        <Link className="helpCabinetLink" href="/cabinet"><UserRound aria-hidden="true" />Личный кабинет</Link>
      </header>

      <main className="helpMain">
        <Link className="backLink" href="/"><ArrowLeft aria-hidden="true" />На главную</Link>

        <section className="helpIntro" aria-labelledby="help-title">
          <div>
            <h1 id="help-title">Помощь с подключением</h1>
            <p>Оплата, управление подпиской и персональная ссылка подключения находятся на сайте. Telegram нужен для подтверждения входа и уведомлений, но не является промежуточным шагом перед оплатой.</p>
          </div>
          <span className="helpIntroIcon" aria-hidden="true"><CircleHelp /></span>
        </section>

        <section className="helpStart" id="connection" aria-labelledby="help-start-title">
          <div className="helpSectionTitle">
            <MonitorSmartphone aria-hidden="true" />
            <div><h2 id="help-start-title">Как начать</h2><p>Прямой маршрут от кабинета до подключения.</p></div>
          </div>
          <ol className="helpSteps">
            <li><span>01</span><div><strong>Откройте кабинет</strong><p>Подтвердите вход через Telegram, если сайт попросит авторизацию.</p></div></li>
            <li><span>02</span><div><strong>Купите или продлите</strong><p>Если доступа нет, выберите срок и оплатите подписку прямо на сайте.</p></div></li>
            <li><span>03</span><div><strong>Подключите устройство</strong><p>Во вкладке «Устройства» откройте персональную ссылку подписки.</p></div></li>
          </ol>
          <div className="helpActions">
            <Link className="helpPrimary" href="/cabinet"><UserRound aria-hidden="true" />Открыть личный кабинет<ArrowRight aria-hidden="true" /></Link>
            <Link className="helpSecondary" href="/buy/res-connect"><CreditCard aria-hidden="true" />Купить или продлить</Link>
          </div>
        </section>

        <section className="helpFaq" aria-labelledby="faq-title">
          <div className="helpSectionTitle">
            <CircleHelp aria-hidden="true" />
            <div><h2 id="faq-title">Частые вопросы</h2><p>Короткие ответы на самые частые ситуации.</p></div>
          </div>
          <div className="helpFaqList">
            {faq.map((item, index) => (
              <details key={item.question} open={index === 0}>
                <summary>{item.question}<RefreshCw aria-hidden="true" /></summary>
                <p>{item.answer}</p>
              </details>
            ))}
          </div>
        </section>

        <section className="helpSupport" aria-labelledby="help-support-title">
          <span><Headphones aria-hidden="true" /></span>
          <div><h2 id="help-support-title">Нужен живой ответ?</h2><p>Напишите поддержке в Telegram и опишите, на каком шаге возникла проблема.</p></div>
          <a href={SUPPORT_URL} target="_blank" rel="noopener noreferrer">Написать поддержке<ArrowRight aria-hidden="true" /></a>
        </section>
      </main>

      <SiteFooter />
    </div>
  );
}
