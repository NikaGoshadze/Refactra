import Link from "next/link";
import { BrandMark } from "@/components/brand-mark";

/** `showNav` is false for visitors who are signed out or waiting for access; their logo links to the sign-in page.
 * The links load their page ahead of time, so it opens without a wait. */
export function TopBar({ showNav = true, home = "/" }: { showNav?: boolean; home?: "/" | "/sign-in" }) {
  return (
    <header className="topbar">
      <Link className="brand" href={home} prefetch aria-label={home === "/" ? "Refactra home" : "Refactra"}>
        <BrandMark />Refactra
      </Link>
      {showNav && <nav className="topnav" aria-label="Main">
        <Link href="/" prefetch>Workspace</Link>
        <Link href="/history" prefetch>History</Link>
      </nav>}
    </header>
  );
}
