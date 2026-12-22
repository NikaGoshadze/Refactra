import type { Metadata } from "next";
import { PrivacyPanel } from "@/components/privacy-panel";

export const metadata: Metadata = { title: "Privacy · Refactra" };

export default function PrivacyPage() {
  return <PrivacyPanel />;
}
