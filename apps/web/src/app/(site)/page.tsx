import { RepositoryConnection } from "@/components/repository-connection";
import type { Metadata } from "next";

export const metadata: Metadata = { title: "Workspace · Refactra" };

export default function Home() {
  return (
    <main>
      <RepositoryConnection>
        <h1 className="page-title">Workspace</h1>
      </RepositoryConnection>
    </main>
  );
}
