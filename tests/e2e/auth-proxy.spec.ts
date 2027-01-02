import type { Page } from "@playwright/test";
import { test, expect, AGREED, OAUTH_COOKIE, SESSION_COOKIE, CLEAR_OAUTH, CLEAR_SESSION, RUN_PATH } from "../fixtures/auth-proxy";

test.beforeEach(async ({ authProxy: proxy }) => { proxy.calls.length = 0; });

test("login redirects reach the browser with the OAuth cookie", async ({ authProxy: proxy, request }) => {
  const response = await request.get(`${proxy.origin}/api/v1/auth/github/login`, {
    maxRedirects: 0, headers: { Cookie: `${AGREED.name}=${AGREED.value}` },
  });
  expect(response.status()).toBe(302);
  expect(response.headers().location).toBe("https://github.com/login/oauth/authorize?client_id=fixture");
  expect(response.headersArray().filter((item) => item.name.toLowerCase() === "set-cookie").map((item) => item.value)).toEqual([OAUTH_COOKIE]);
  expect(response.headers()["referrer-policy"]).toBe("no-referrer");
  expect(proxy.calls).toHaveLength(1);
  // The agreement is the website's own; the API never sees it.
  expect(proxy.calls[0].headers.cookie).toBeUndefined();
});

test("only the address Caddy sets reaches the API, and a limit's waiting time reaches the browser", async ({ authProxy: proxy, request }) => {
  const forwarded = { "X-Forwarded-For": "6.6.6.6", "X-Real-IP": "6.6.6.6", Forwarded: "for=6.6.6.6" };
  await request.get(`${proxy.origin}/api/v1/auth/session`, { headers: { ...forwarded, "X-Refactra-Client-IP": "8.8.8.8" } });
  await request.get(`${proxy.origin}/api/v1/auth/session`, { headers: forwarded });
  expect(proxy.calls.map((call) => call.headers["x-refactra-client-ip"])).toEqual(["8.8.8.8", undefined]);
  for (const { headers } of proxy.calls) {
    expect(Object.keys(headers).filter((name) => /forwarded|real-ip/.test(name))).toEqual([]);
  }
  const busy = await request.get(`${proxy.origin}/api/v1/auth/github/callback?code=busy`, { maxRedirects: 0 });
  expect(busy.status()).toBe(429);
  expect(busy.headers()["retry-after"]).toBe("5");
});

for (const [name, cookie] of [["no agreement", ""], ["an older agreement", `${AGREED.name}=2020-01-01`]]) {
  test(`opening the GitHub sign-in address with ${name} leads to the sign-in page`, async ({ authProxy: proxy, request }) => {
    for (const [query, page] of [
      ["", "/sign-in"], ["?next=%2Fhistory", "/sign-in?next=%2Fhistory"], ["?next=%2F%2Foutside.example", "/sign-in"],
    ]) {
      const response = await request.get(`${proxy.origin}/api/v1/auth/github/login${query}`, { maxRedirects: 0, headers: { Cookie: cookie } });
      expect(response.status()).toBe(302);
      expect(response.headers().location).toBe(page);
      expect(response.headers()["cache-control"]).toBe("no-store");
      expect(response.headers()["set-cookie"]).toBeUndefined();
    }
    expect(proxy.calls).toHaveLength(0);
  });
}

test("callback preserves multiple cookie headers and session status", async ({ authProxy: proxy, request }) => {
  const response = await request.get(`${proxy.origin}/api/v1/auth/github/callback?code=fixture-code&state=fixture-state`, {
    maxRedirects: 0, headers: { Cookie: "refactra_oauth=fixture-attempt; analytics=private" },
  });
  expect(response.status()).toBe(302);
  expect(response.headers().location).toBe(`${proxy.origin}/`);
  expect(response.headersArray().filter((item) => item.name.toLowerCase() === "set-cookie").map((item) => item.value)).toEqual([SESSION_COOKIE, CLEAR_OAUTH]);
  expect(response.headers()["referrer-policy"]).toBe("no-referrer");
  expect(proxy.calls[0].url).toBe("/api/v1/auth/github/callback?code=fixture-code&state=fixture-state");
  expect(proxy.calls[0].headers.cookie).toBe("refactra_oauth=fixture-attempt");
  const status = await request.get(`${proxy.origin}/api/v1/auth/session`);
  expect(status.status()).toBe(200);
  expect(status.headers()["cache-control"]).toBe("no-store");
  expect(await status.json()).toEqual({ authenticated: true, user: { user_id: 12345, login: "fixture-user" } });
});

test("a failed callback keeps the authorization URL out of the referrer", async ({ authProxy: proxy, request }) => {
  const response = await request.get(`${proxy.origin}/api/v1/auth/github/callback?error=access_denied&state=fixture-state`, {
    maxRedirects: 0, headers: { Cookie: "refactra_oauth=fixture-attempt" },
  });
  expect(response.status()).toBe(400);
  expect(response.headers()["referrer-policy"]).toBe("no-referrer");
  expect(response.headers()["cache-control"]).toBe("no-store");
  expect(response.headersArray().filter((item) => item.name.toLowerCase() === "set-cookie").map((item) => item.value)).toEqual([CLEAR_OAUTH]);
  expect(await response.json()).toEqual({ error: { code: "oauth_denied" } });
});

test("non-authentication routes keep the default referrer policy", async ({ authProxy: proxy, request }) => {
  const response = await request.get(`${proxy.origin}/api/v1/repositories/42`);
  expect(response.status()).toBe(401);
  expect(response.headers()["referrer-policy"]).toBeUndefined();
});

test("logout preserves CSRF headers and returns an empty 204 with cookie deletion", async ({ authProxy: proxy, request }) => {
  const response = await request.post(`${proxy.origin}/api/v1/auth/logout`, {
    headers: { Origin: proxy.origin, "X-Refactra-CSRF": "1", Cookie: "refactra_session=fixture-session" },
  });
  expect(response.status()).toBe(204);
  expect(await response.body()).toHaveLength(0);
  expect(response.headersArray().filter((item) => item.name.toLowerCase() === "set-cookie").map((item) => item.value)).toEqual([CLEAR_SESSION, CLEAR_OAUTH]);
  expect(proxy.calls[0].headers.origin).toBe(proxy.origin);
  expect(proxy.calls[0].headers["x-refactra-csrf"]).toBe("1");
});

for (const origin of [undefined, "https://untrusted.example"]) {
  test(`logout does not invent or replace Origin: ${origin ?? "missing"}`, async ({ authProxy: proxy, request }) => {
    const response = await request.post(`${proxy.origin}/api/v1/auth/logout`, {
      headers: { "X-Refactra-CSRF": "1", ...(origin ? { Origin: origin } : {}) },
    });
    expect(response.status()).toBe(403);
    expect(proxy.calls[0].headers.origin).toBe(origin);
    expect(await response.json()).toEqual({ error: { code: "csrf_rejected" } });
  });
}

for (const [method, route] of [["GET", "auth/logout"], ["HEAD", "auth/logout"], ["POST", "auth/session"], ["POST", "auth/github/callback"], ["GET", "auth/private"]]) {
  test(`blocks unlisted route/method: ${method} ${route}`, async ({ authProxy: proxy, request }) => {
    const response = await request.fetch(`${proxy.origin}/api/v1/${route}`, { method });
    expect(response.status()).toBe(404);
    expect(proxy.calls).toHaveLength(0);
  });
}

test.describe("account controls", () => {
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/capabilities", (route) => route.fulfill({ json: { mock_enabled: true } }));
  });

  test("privacy is public and only the confirmed login can delete the account", async ({ authProxy, page, context }) => {
    await page.goto(authProxy.origin);
    await page.getByRole("link", { name: "Privacy", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Privacy and account data" })).toBeVisible();
    await expect(page.getByText("Sign in above to delete your account.")).toBeVisible();
    await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: authProxy.origin, httpOnly: true }]);
    await page.reload();
    // The GitHub avatar is fetched without telling GitHub which page shows it.
    await expect(page.locator('img[src^="https://avatars.githubusercontent.com/"]'))
      .toHaveAttribute("referrerpolicy", "no-referrer");
    const button = page.getByRole("button", { name: "Permanently delete my account" });
    await page.getByLabel("Type your GitHub login").fill("someone-else");
    await expect(button).toBeDisabled();
    await page.getByLabel("Type your GitHub login").fill("FIXTURE-USER");
    // Let the first call reach the upstream fixture to exercise the real proxy.
    await button.click();
    await expect(page.getByRole("region", { name: "Delete your Refactra account" }).getByRole("alert")).toBeVisible();
    const deletion = authProxy.calls.find((call) => call.url === "/api/v1/account/delete");
    expect(deletion?.headers.origin).toBe(authProxy.origin);
    expect(deletion?.headers["x-refactra-csrf"]).toBe("1");
    expect(deletion?.headers.cookie).toBe("refactra_session=fixture-session");
    await page.route("**/api/v1/account/delete", (route) => {
      expect(route.request().postDataJSON()).toEqual({ confirm_login: "FIXTURE-USER" });
      return route.fulfill({ json: { deleted: true, runs_cleared: 1 } });
    });
    await button.click();
    await expect(page.getByText("Your Refactra account has been deleted.")).toBeVisible();
    await expect(button).toHaveCount(0);
  });

  test("anonymous users can start GitHub sign-in", async ({ authProxy, page }, testInfo) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    await page.goto(`${authProxy.origin}/history`);
    await expect(page).toHaveURL(`${authProxy.origin}/sign-in?next=%2Fhistory`);
    const account = page.getByRole("region", { name: "Sign in to Refactra" });
    await account.getByRole("checkbox").check();
    await expect(account.getByRole("link", { name: "Sign in with GitHub" }))
      .toHaveAttribute("href", "/api/v1/auth/github/login?next=%2Fhistory");
    await page.screenshot({ path: testInfo.outputPath("account-anonymous.png"), fullPage: true });
    // Intercept navigation so this UI test never visits the real GitHub site.
    await page.route("**/api/v1/auth/github/login?next=*", (route) => route.fulfill({
      contentType: "text/html", body: "<h1>GitHub authorization handoff</h1>",
    }));
    await account.getByRole("link", { name: "Sign in with GitHub" }).click();
    await expect(page.getByRole("heading", { name: "GitHub authorization handoff" })).toBeVisible();
    expect(pageErrors).toEqual([]);
  });

  test("signed-in users can log out through the proxy on mobile", async ({ authProxy, page, context }, testInfo) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: authProxy.origin, httpOnly: true, sameSite: "Lax" }]);
    await page.goto(authProxy.origin);
    const account = page.getByRole("region", { name: "GitHub account" });
    await account.locator("summary").click();
    await expect(account.getByText("Signed in as fixture-user")).toBeVisible();
    expect(await page.evaluate(() => document.cookie)).not.toContain("refactra_session");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath("account-signed-in-mobile.png"), fullPage: true });
    await account.getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(page).toHaveURL(`${authProxy.origin}/sign-in`);
    await expect(page.getByRole("button", { name: "Sign in with GitHub" })).toBeVisible();
    const logout = authProxy.calls.find((call) => call.url === "/api/v1/auth/logout");
    expect(logout?.headers.origin).toBe(authProxy.origin);
    expect(logout?.headers["x-refactra-csrf"]).toBe("1");
    expect((await context.cookies()).some((cookie) => cookie.name === "refactra_session")).toBe(false);
  });

  test("a rejected logout keeps the account visible and explains the failure", async ({ authProxy, page, context }) => {
    await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: authProxy.origin, httpOnly: true }]);
    await page.route("**/api/v1/auth/logout", (route) => route.fulfill({ status: 403, json: { error: { message: "Logout was rejected." } } }));
    await page.goto(authProxy.origin);
    const account = page.getByRole("region", { name: "GitHub account" });
    await account.locator("summary").click();
    await account.getByRole("button", { name: "Sign out", exact: true }).click();
    await expect(account.getByRole("alert")).toHaveText("Logout was rejected.");
    await expect(account.getByText("Signed in as fixture-user")).toBeVisible();
    await expect(account.getByRole("button", { name: "Sign out", exact: true })).toBeEnabled();
    await expect(account.getByRole("link", { name: "Sign in" })).toHaveCount(0);
  });

  test("an unavailable session is unknown until a successful retry", async ({ authProxy, page }) => {
    let attempts = 0;
    await page.route("**/api/v1/auth/session", (route) => ++attempts === 1
      ? route.fulfill({ status: 503, json: { error: { message: "Account service unavailable." } } })
      : route.continue());
    // The public privacy page keeps the account bar for signed-out visitors.
    await page.goto(`${authProxy.origin}/privacy`);
    const account = page.getByRole("region", { name: "GitHub account" });
    await expect(account.getByRole("alert")).toHaveText("Account service unavailable.");
    await expect(account.getByRole("link", { name: "Sign in" })).toHaveCount(0);
    await account.getByRole("button", { name: "Retry account" }).click();
    // Signing in from here goes through the page that asks for the agreement, and comes back.
    await expect(account.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in?next=%2Fprivacy");
    await expect(account.getByRole("alert")).toHaveCount(0);
  });
});

test("the mock page answers 404 unless the API reports mock mode on", async ({ authProxy: proxy, request }) => {
  // The fixture API has no capabilities route, like an API that cannot confirm mock mode.
  const response = await request.get(`${proxy.origin}/dev/mock-run`);
  expect(response.status()).toBe(404);
  expect(await response.text()).not.toContain("Start mock run");
  expect(proxy.calls.some((call) => call.url === "/api/v1/capabilities")).toBe(true);
});

test("pages carry a Content-Security-Policy with a fresh nonce on their scripts", async ({ authProxy: proxy, request }) => {
  const nonces: string[] = [];
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const response = await request.get(`${proxy.origin}/sign-in`);
    const policy = response.headers()["content-security-policy"];
    expect(policy).toContain("default-src 'self'");
    expect(policy).toContain("object-src 'none'");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).not.toContain("unsafe-eval");
    const nonce = /'nonce-([^']+)'/.exec(policy)?.[1];
    expect(nonce).toBeTruthy();
    // Next.js puts this response's nonce on the scripts it renders.
    expect(await response.text()).toContain(`nonce="${nonce}"`);
    nonces.push(nonce!);
  }
  expect(nonces[0]).not.toBe(nonces[1]);
  // The API proxy's JSON responses don't need one.
  const api = await request.get(`${proxy.origin}/api/v1/auth/session`);
  expect(api.headers()["content-security-policy"]).toBeUndefined();
});

test("injected markup cannot run script", async ({ authProxy: proxy, context }) => {
  // Its own page: the shared page fixture fails any test that logs a violation.
  const page = await context.newPage();
  await page.goto(`${proxy.origin}/sign-in`);
  const blocked = page.waitForEvent("console", (message) => /Content Security Policy/i.test(message.text()));
  // What an injection through untrusted text would look like: markup with an inline handler.
  await page.evaluate(() => {
    document.body.insertAdjacentHTML("beforeend", '<img src="/missing.png" onerror="window.__injected = true">');
  });
  await blocked;
  expect(await page.evaluate(() => (window as unknown as { __injected?: boolean }).__injected)).toBeUndefined();
});

test("the privacy page states how long run content is kept", async ({ authProxy: proxy, page }, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  proxy.capabilities = { run_retention_days: 90 };
  // The text is in the page as the server sends it, so nothing below it moves later.
  const response = await page.goto(`${proxy.origin}/privacy`).finally(() => { proxy.capabilities = null; });
  expect(await response!.text()).toContain("Refactra deletes this content 90 days after");
  const perRun = page.locator("dd", { hasText: "selected source excerpts" });
  await expect(perRun).toContainText("Refactra deletes this content 90 days after a run's last activity");
  // The avatar comes from GitHub; the page says so.
  await expect(page.locator("dd", { hasText: "profile picture" })).toContainText("GitHub sees your IP address");
  await expect(page.getByRole("link", { name: "support@refactra.dev" })).toHaveAttribute("href", "mailto:support@refactra.dev");
  await page.locator(".privacy-facts").screenshot({ path: testInfo.outputPath("privacy-retention-desktop.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.locator(".privacy-facts").screenshot({ path: testInfo.outputPath("privacy-retention-mobile.png") });
});

for (const [name, width, height] of [["desktop", 1280, 800], ["phone", 390, 844]] as const) {
  test(`the privacy page stays still while the account is checked on ${name}`, async ({ authProxy: proxy, page, context }) => {
    await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: proxy.origin, httpOnly: true }]);
    await page.setViewportSize({ width, height });
    const answer = Promise.withResolvers<void>();
    await page.route("**/api/v1/auth/session", async (route) => { await answer.promise; await route.continue(); });
    await page.goto(`${proxy.origin}/privacy`);
    await page.evaluate(() => document.fonts.ready.then(() => undefined));
    const places = () => page.locator(".brand, .topnav, h1, .privacy-facts > div, h2, .danger-form, .danger-form > *").evaluateAll((items) =>
      items.map((item) => { const box = item.getBoundingClientRect(); return [item.tagName, box.x, box.y, box.width, box.height].join(" "); }));
    const login = page.getByLabel("Type your GitHub login");
    await expect(login).toBeDisabled();
    const before = await places();
    answer.resolve();
    await expect(login).toBeEnabled();
    expect(await places()).toEqual(before);
  });
}

test("without the retention period the privacy page claims none", async ({ authProxy: proxy, page }) => {
  // The fixture API has no capabilities route, like an API that cannot be reached.
  await page.goto(`${proxy.origin}/privacy`);
  const perRun = page.locator("dd", { hasText: "selected source excerpts" });
  await expect(perRun).toBeVisible();
  await expect(perRun).not.toContainText("deletes this content");
});

/** Records the page fades each view transition runs, as [pseudo-element, duration in ms]. */
function recordFades() {
  const fades: [string, number][][] = [];
  Object.assign(window, { fades });
  const start = document.startViewTransition.bind(document);
  document.startViewTransition = (...options) => {
    const transition = start(...options);
    void transition.ready.then(() => fades.push(document.getAnimations()
      .filter((animation) => (animation as CSSAnimation).animationName === "page-fade")
      .map((animation) => animation.effect as KeyframeEffect)
      .map((effect) => [effect.pseudoElement!.split("(")[0], Number(effect.getTiming().duration)])), () => undefined);
    return transition;
  };
}
const fades = (page: Page) => page.evaluate(() => (window as unknown as { fades: [string, number][][] }).fades);

for (const [motion, out, into] of [["no-preference", 100, 200], ["reduce", 0, 0]] as const) {
  test(`the header stays put and every page fades the same way (motion: ${motion})`, async ({ authProxy: proxy, page, context }) => {
    await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: proxy.origin, httpOnly: true }]);
    await page.emulateMedia({ reducedMotion: motion });
    await page.addInitScript(recordFades);
    await page.goto(proxy.origin);
    const header = page.locator(".site-header");
    const account = page.getByRole("region", { name: "GitHub account" });
    await expect(account.locator("summary")).toBeVisible();
    const place = await header.boundingBox();
    await header.evaluate((element) => element.setAttribute("data-kept", ""));
    const nav = page.getByRole("navigation", { name: "Main" });
    const changes: [string, () => Promise<void>][] = [
      ["/history", () => nav.getByRole("link", { name: "History" }).click()],
      [RUN_PATH.replace("/api/v1", ""), () => page.getByRole("link", { name: "Extract the cart calculation" }).click()],
      ["/", () => nav.getByRole("link", { name: "Workspace" }).click()],
      ["/privacy", async () => {
        await account.locator("summary").click();
        await account.getByRole("link", { name: "Privacy and your data" }).click();
      }],
      ["/", () => page.getByRole("link", { name: "Refactra home" }).click()],
    ];
    for (const [index, [path, follow]] of changes.entries()) {
      await follow();
      await expect(page).toHaveURL(proxy.origin + path);
      await expect.poll(async () => (await fades(page)).length).toBe(index + 1);
      // The same element in the same place, with the account known throughout and its menu closed.
      await expect(page.locator(".site-header[data-kept]")).toHaveCount(1);
      expect(await header.boundingBox()).toEqual(place);
      await expect(account.locator("details:not([open]) summary")).toBeVisible();
    }
    for (const change of await fades(page)) {
      expect(new Map(change)).toEqual(new Map([["::view-transition-old", out], ["::view-transition-new", into]]));
    }
  });
}

test("the sign-in and privacy pages share the header for signed-out visitors", async ({ authProxy: proxy, page }) => {
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await page.goto(`${proxy.origin}/sign-in`);
    const logo = page.locator(".site-header .brand");
    const place = await logo.boundingBox();
    await page.getByRole("link", { name: "Privacy", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Privacy and account data" })).toBeVisible();
    await expect(page.getByRole("region", { name: "GitHub account" }).getByRole("link", { name: "Sign in" })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
    expect(await logo.boundingBox()).toEqual(place);
    await logo.click();
    await expect(page).toHaveURL(`${proxy.origin}/sign-in`);
    expect(await logo.boundingBox()).toEqual(place);
  }
});
