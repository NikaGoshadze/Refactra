import type { Metadata } from "next";
import { PrivacyPanel } from "@/components/privacy-panel";
import { TopBar } from "@/components/top-bar";

export const metadata: Metadata = { title: "Privacy · Refactra" };

export default function PrivacyPage() {
  return (
    <div className="workspace">
      <TopBar />
      <PrivacyPanel />
    </div>
  );
}
