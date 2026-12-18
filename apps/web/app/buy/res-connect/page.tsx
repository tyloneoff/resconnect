import type { Metadata } from "next";
import { ResConnectCheckout } from "@/components/res-connect-checkout";

export const metadata: Metadata = {
  title: "Оплата RES Connect",
  description: "Выберите срок, устройства и удобный способ оплаты RES Connect.",
};

export default function ResConnectCheckoutPage() {
  return <ResConnectCheckout />;
}
