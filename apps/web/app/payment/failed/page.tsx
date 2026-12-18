import type { Metadata } from "next";
import { PaymentFailed } from "@/components/payment-failed";
import { SUPPORT_URL } from "@/lib/public-config";

export const metadata: Metadata = {
  title: "Оплата не завершена — RES Connect",
  robots: { index: false, follow: false },
};

export default function PaymentFailedPage() {
  return <PaymentFailed supportUrl={SUPPORT_URL} />;
}
