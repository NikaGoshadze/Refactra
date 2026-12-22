import Link from "next/link";
import { BrandMark } from "@/components/brand-mark";

/** `showNav` is false for visitors who are signed out or waiting for access. */
export function TopBar({ showNav = true }: { showNav?: boolean }) {
  return (
    <header className="topbar">
      <Link className="brand" href="/" aria-label="Refactra home">
        <BrandMark />Refactra
      </Link>
      {showNav && <nav className="topnav" aria-label="Main">
        <Link href="/">Workspace</Link>
        <Link href="/history">History</Link>
      </nav>}
    </header>
  );
}
