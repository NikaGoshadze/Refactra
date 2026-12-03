import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { TopBar } from "@/components/top-bar";
import { WaitlistReview } from "@/components/waitlist-review";

export const metadata: Metadata = { title: "Review access request · Refactra" };

export default async function WaitlistReviewPage({ searchParams }: {
  searchParams: Promise<{ user?: string | string[]; decision?: string | string[] }>;
}) {
  const { user, decision } = await searchParams;
  if (typeof user !== "string" || !/^[1-9][0-9]{0,18}$/.test(user)) notFound();
  const action = decision === "approve" || decision === "decline" ? decision : undefined;
  return <div className="workspace">
    <TopBar showNav={false} />
    <main><WaitlistReview key={user} userId={user} decision={action} /></main>
  </div>;
}
