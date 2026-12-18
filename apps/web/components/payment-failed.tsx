"use client";

import Link from "next/link";
import { ArrowRight, CircleAlert } from "lucide-react";

export function PaymentFailed({ supportUrl }: { supportUrl: string }) {
  return (
    <main className="paymentResult paymentStatus paymentStatus--failed">
      <section>
        <span className="paymentResultIcon" aria-hidden="true"><CircleAlert /></span>
        <p className="paymentResultKicker">RES Connect · статус покупки</p>
        <h1>Оплата не завершена</h1>
        <p>Доступ не создан. Если деньги всё же списались, не повторяйте оплату — данные покупки сохранены на 24 часа для безопасной повторной проверки.</p>
        <Link className="paymentPrimaryLink" href="/buy/res-connect">Вернуться к оплате <ArrowRight aria-hidden="true" /></Link>
        <a className="paymentSupport" href={supportUrl} target="_blank" rel="noopener noreferrer">Написать поддержке</a>
        <Link className="paymentHomeLink" href="/">На главную</Link>
      </section>
    </main>
  );
}
