import type { Metadata } from "next";
import { RunHistory } from "@/components/run-history";
import { TopBar } from "@/components/top-bar";

export const metadata: Metadata = { title: "History · Refactra" };

export default function HistoryPage() {
  return (
    <div className="workspace">
      <TopBar />
      <main>
        <h1 className="page-title">History</h1>
        <RunHistory />
      </main>
      <footer><span>Refactra</span><span>Run history</span></footer>
    </div>
  );
}
