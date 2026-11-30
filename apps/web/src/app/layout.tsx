import type { Metadata } from "next";
// Self-hosted OFL fonts: Mona Sans for interface text, Monaspace Neon for code.
import "@fontsource-variable/mona-sans";
import "@fontsource/monaspace-neon/400.css";
import "@fontsource/monaspace-neon/600.css";
import "./globals.css";
import { NavigationProgress } from "@/components/navigation-progress";

// Each page is rendered per request so its scripts carry that response's CSP nonce (proxy.ts).
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Refactra",
  description: "Refactra plans a refactoring of your GitHub repository, writes the change and its tests, and opens a draft pull request once you approve each step.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body><NavigationProgress />{children}</body></html>;
}
