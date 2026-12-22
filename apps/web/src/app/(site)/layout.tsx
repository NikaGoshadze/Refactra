import { cookies } from "next/headers";
import { SiteShell } from "@/components/site-shell";
import { SESSION_COOKIES } from "@/lib/navigation";

/** Keeps one header mounted while the pages below it change. */
export default async function SiteLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  const store = await cookies();
  return <SiteShell hasCookie={SESSION_COOKIES.some((name) => store.has(name))}>{children}</SiteShell>;
}
