import { ViewTransition } from "react";

/** Next.js mounts a new template for each page, so every page change fades the same way (globals.css).
 * The header is in the layout and stays still. */
export default function PageTransition({ children }: Readonly<{ children: React.ReactNode }>) {
  return <ViewTransition enter="page" exit="page" default="none">{children}</ViewTransition>;
}
