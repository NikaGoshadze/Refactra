import type { Metadata } from "next";
import { WaitlistPanel } from "@/components/waitlist-panel";

export const metadata: Metadata = { title: "Waitlist · Refactra" };

export default function WaitlistPage() {
  return <main><WaitlistPanel /></main>;
}
