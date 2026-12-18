import type { Metadata } from "next";
import { PaymentSuccess } from "@/components/payment-success";
import { SUPPORT_URL } from "@/lib/public-config";

export const metadata: Metadata = {
  title: "Статус оплаты — RES Connect",
  description: "Проверка платежа и получение ссылки RES Connect.",
  robots: { index: false, follow: false },
};

export default function PaymentSuccessPage() {
  return <PaymentSuccess supportUrl={SUPPORT_URL} />;
}
