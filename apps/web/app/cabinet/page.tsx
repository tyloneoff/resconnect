import type { Metadata } from "next";
import { CabinetDashboard } from "@/components/cabinet-dashboard";

export const metadata: Metadata = { title: "Личный кабинет RES Connect" };

export default function CabinetPage() { return <CabinetDashboard />; }
