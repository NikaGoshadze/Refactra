import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { RunConsole } from "@/components/run-console";
import { TopBar } from "@/components/top-bar";
import { readCapabilities } from "@/lib/capabilities";

export const metadata: Metadata = { title: "Mock run · Refactra development" };

export const dynamic = "force-dynamic";

// Development only and not linked from the site. It exists only while the API has mock mode on,
// so a production site answers 404 instead of showing a page that cannot work. Any failure counts as off.
export default async function MockRunPage() {
  if ((await readCapabilities())?.mock_enabled !== true) notFound();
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
