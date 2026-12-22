import { SiteShell } from "@/components/site-shell";

/** Keeps one header mounted while the pages below it change. */
export default function SiteLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <SiteShell>{children}</SiteShell>;
}
