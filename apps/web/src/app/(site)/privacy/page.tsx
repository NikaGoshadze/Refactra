import type { Metadata } from "next";
import { PrivacyPanel } from "@/components/privacy-panel";
import { readCapabilities } from "@/lib/capabilities";

export const metadata: Metadata = { title: "Privacy · Refactra" };

export default async function PrivacyPage() {
  // Read before the page is sent, so the text does not grow after it appears.
  const days = (await readCapabilities())?.run_retention_days;
  return <PrivacyPanel retentionDays={typeof days === "number" ? days : null} />;
}
