import Link from "next/link";
import { BrandMark } from "@/components/brand-mark";

/** `showNav` is false for visitors who are signed out or waiting for access; their logo links to the sign-in page.
 * The links load their page ahead of time, so it opens without a wait. `onHome` runs when the logo or the
 * Workspace link is followed in this tab. */
export function TopBar({ showNav = true, home = "/", onHome }: {
  showNav?: boolean; home?: "/" | "/sign-in"; onHome?: () => void;
}) {
  return (
    <header className="topbar">
      <Link className="brand" href={home} prefetch onNavigate={onHome} aria-label={home === "/" ? "Refactra home" : "Refactra"}>
        <BrandMark />Refactra
      </Link>
      {showNav && <nav className="topnav" aria-label="Main">
        <Link href="/" prefetch onNavigate={onHome}>Workspace</Link>
        <Link href="/history" prefetch>History</Link>
      </nav>}
    </header>
  );
}
