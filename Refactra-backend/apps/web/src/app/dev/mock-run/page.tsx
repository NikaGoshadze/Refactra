import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { RunConsole } from "@/components/run-console";
import { TopBar } from "@/components/top-bar";

export const metadata: Metadata = { title: "Mock run · Refactra development" };

export const dynamic = "force-dynamic";

/** Whether the API has mock mode on. Production mode never allows it, and any failure counts as off. */
async function mockEnabled(): Promise<boolean> {
  try {
    const response = await fetch(`${process.env.REFACTRA_API_URL ?? "http://127.0.0.1:8000"}/api/v1/capabilities`, {
      cache: "no-store", signal: AbortSignal.timeout(3000),
    });
    return response.ok && (await response.json()).mock_enabled === true;
  } catch {
    return false;
  }
}

// Development only and not linked from the site. It exists only while the API has mock mode on,
// so a production site answers 404 instead of showing a page that cannot work.
export default async function MockRunPage() {
  if (!(await mockEnabled())) notFound();
  return (
    <div className="workspace">
      <TopBar />
      <main>
        <header className="page-heading">
          <p className="eyebrow">DEVELOPMENT ONLY</p>
          <h1>Mock run</h1>
          <p className="intro-copy">Sends a task through PostgreSQL to the mock worker without GitHub or a model.</p>
        </header>
        <RunConsole />
      </main>
    </div>
  );
}
