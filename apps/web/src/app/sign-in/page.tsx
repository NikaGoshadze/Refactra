import type { Metadata } from "next";
import Link from "next/link";
import {
  BeakerIcon, ChecklistIcon, CommentIcon, GitPullRequestDraftIcon, PersonIcon,
} from "@primer/octicons-react";
import { BeforeAfter } from "@/components/before-after";
import { SignInCard } from "@/components/sign-in-card";
import { safeNext } from "@/lib/navigation";

export const metadata: Metadata = { title: "Sign in · Refactra" };

// The workflow as a small job graph, like GitHub Actions: four steps, two human checkpoints.
const STEPS = [
  { icon: CommentIcon, title: "Describe", detail: "Your task, your repo" },
  { icon: ChecklistIcon, title: "Plan", detail: "Refactra proposes", approve: true },
  { icon: BeakerIcon, title: "Code + tests", detail: "Run in a sandbox" },
  { icon: GitPullRequestDraftIcon, title: "Draft PR", detail: "Opened on GitHub", approve: true },
];

function Flow() {
  return (
    <ol className="signin-flow" aria-label="How Refactra works">
      {STEPS.map(({ icon: Icon, title, detail, approve }) => <li key={title}>
        <div className="flow-node">
          <Icon size={16} aria-hidden="true" />
          <span><strong>{title}</strong><small>{detail}</small></span>
        </div>
        {approve && <span className="flow-approve"><PersonIcon size={12} aria-hidden="true" />You approve</span>}
      </li>)}
    </ol>
  );
}


export default async function SignInPage({ searchParams }: { searchParams: Promise<{ next?: string | string[] }> }) {
  const { next } = await searchParams;
  const target = safeNext(typeof next === "string" ? next : null);
  return (
    <div className="workspace signin-page">
      <header className="signin-top">
        <Link className="brand" href="/sign-in" aria-label="Refactra">
          <span className="brand-mark" aria-hidden="true">r/</span>Refactra
        </Link>
        <Link className="signin-privacy" href="/privacy">Privacy</Link>
      </header>
      <main className="signin-grid">
        <section className="signin-pitch" aria-labelledby="signin-title">
          <h1 id="signin-title">Refactoring you review before it reaches GitHub.</h1>
          <Flow />
          <BeforeAfter />
        </section>
        <SignInCard next={target} />
      </main>
    </div>
  );
}
