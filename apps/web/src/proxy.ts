import { NextResponse, type NextRequest } from "next/server";
import { signInPath } from "@/lib/navigation";

const SESSION_COOKIES = ["refactra_session", "__Host-refactra_session"];
// App pages that need a session; other pages are public.
const PROTECTED = /^\/(?:history|waitlist(?:\/review)?|runs(?:\/.*)?)?$/;

/**
 * The Content-Security-Policy for one page response. Scripts run only with this response's
 * nonce (Next.js adds it to its own scripts) or when loaded by such a script, so injected
 * markup cannot run code. Inline style attributes stay allowed; the components use them for
 * sizes and colours. Development adds 'unsafe-eval', which React's dev build needs.
 */
function contentSecurityPolicy(nonce: string, development = process.env.NODE_ENV === "development") {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${development ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https://avatars.githubusercontent.com",
    "font-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");
}

export function proxy(request: NextRequest) {
  // Visitors without a session cookie go straight to the sign-in page. A cookie that has
  // expired on the API passes here; the page then finds the session signed out itself.
  const { pathname, search } = request.nextUrl;
  if (PROTECTED.test(pathname) && !SESSION_COOKIES.some((name) => request.cookies.has(name))) {
    return NextResponse.redirect(new URL(signInPath(pathname + search), request.url));
  }
  const nonce = btoa(crypto.randomUUID());
  const policy = contentSecurityPolicy(nonce);
  // Next.js reads the policy from the request to put the nonce on the scripts it renders.
  const headers = new Headers(request.headers);
  headers.set("Content-Security-Policy", policy);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", policy);
  return response;
}

// Every page, but not the API proxy or static files.
export const config = { matcher: ["/((?!api/|_next/static|_next/image|favicon.ico).*)"] };
