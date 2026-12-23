import { test, expect, AGREED } from "../fixtures/auth-proxy";

test.beforeEach(async ({ page, authProxy }) => {
  authProxy.calls.length = 0;
  await page.route("**/api/v1/capabilities", (route) => route.fulfill({ json: { mock_enabled: true } }));
});

async function signIn(context: import("@playwright/test").BrowserContext, origin: string, value = "fixture-session") {
  await context.addCookies([{ name: "refactra_session", value, url: origin, httpOnly: true }]);
}

test("the sign-in page shows an example before and after and a GitHub-only card", async ({ page, authProxy }, testInfo) => {
  // Reduced motion shows the finished wipe at once, so screenshots are stable.
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${authProxy.origin}/sign-in`);
  await expect(page).toHaveTitle("Sign in · Refactra");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Review every refactor before it reaches GitHub.");
  await expect(page.locator(".signin-cannot")).toContainText("Bake you a cake…");
  const example = page.getByRole("figure", { name: "Example refactor, before and after" });
  await expect(example.getByText("total += item.price * 0.8")).toBeAttached();
  await expect(example.getByText("rate = 0.8 if item.price > 100 else 0.9")).toBeVisible();
  await expect(example.locator(".wipe-results span")).toHaveText(["Plan approved", "6 checks passed in the sandbox", "Draft pull request ready"]);
  // No sample project, file or pull request from a real run appears on the public page.
  await expect(page.locator("body")).not.toContainText(/pizza|AI-Hub/);
  await page.screenshot({ path: testInfo.outputPath("sign-in-desktop.png"), fullPage: true });
  // Home shows the original code. End reveals the full refactor.
  const split = example.getByRole("slider", { name: "Compare before and after" });
  const after = example.locator(".wipe-after");
  await split.focus();
  await page.keyboard.press("Home");
  await expect(split).toHaveValue("0");
  await expect(split).toHaveAttribute("aria-valuetext", "0% of the after version shown");
  await expect(after).toHaveCSS("clip-path", "inset(0px 100% 0px 0px)");
  await page.screenshot({ path: testInfo.outputPath("sign-in-desktop-before.png"), fullPage: true });
  await page.keyboard.press("End");
  await expect(split).toHaveValue("100");
  await expect(split).toHaveAttribute("aria-valuetext", "100% of the after version shown");
  await expect(after).toHaveCSS("clip-path", "inset(0px 0% 0px 0px)");
});

test("the logo shows beside the name, in the browser tab and on phone home screens", async ({ page, authProxy }) => {
  await page.goto(`${authProxy.origin}/sign-in`);
  await expect(page.getByRole("link", { name: "Refactra", exact: true }).locator("svg.brand-mark")).toBeVisible();
  for (const [rel, type] of [["icon", "image/svg+xml"], ["apple-touch-icon", "image/png"]]) {
    const href = await page.locator(`link[rel="${rel}"]`).getAttribute("href");
    const icon = await page.request.get(new URL(href!, page.url()).href);
    expect(icon.status()).toBe(200);
    expect(icon.headers()["content-type"]).toContain(type);
  }
});

test("the GitHub button is in view and both code layers fit on narrow phones", async ({ page, authProxy }, testInfo) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const width of [320, 360, 390]) {
    await test.step(`${width} × 844`, async () => {
      await page.setViewportSize({ width, height: 844 });
      await page.goto(`${authProxy.origin}/sign-in`);
      await page.evaluate(() => document.fonts.ready);

      await expect(page.getByRole("button", { name: "Sign in with GitHub" })).toBeInViewport({ ratio: 1 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      const flow = page.locator(".signin-flow li");
      const rowStarts = await flow.evaluateAll((steps) => steps.map((step) => step.getBoundingClientRect().top));
      expect(rowStarts[0]).toBe(rowStarts[1]);
      expect(rowStarts[2]).toBe(rowStarts[3]);
      expect(rowStarts[2]).toBeGreaterThan(rowStarts[0]);
      const example = page.getByRole("figure", { name: "Example refactor, before and after" });
      const code = example.locator(".wipe-code");
      await expect(code).toHaveCount(2);
      expect(await code.evaluateAll((layers) => layers.map((layer) => layer.scrollWidth <= layer.clientWidth)))
        .toEqual([true, true]);
      await page.screenshot({ path: testInfo.outputPath(`sign-in-mobile-${width}.png`), fullPage: true });
    });
  }
});

test("the before/after wipe plays once and ends on the after version with the results", async ({ page, authProxy }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.goto(`${authProxy.origin}/sign-in`);
  const stage = page.locator(".wipe-stage");
  expect(await stage.evaluate((element) => getComputedStyle(element).animationName)).toBe("wipe-reveal");
  const last = page.locator(".wipe-results span").last();
  await expect.poll(() => last.evaluate((element) => getComputedStyle(element).opacity), { timeout: 6000 }).toBe("1");
  expect(await stage.evaluate((element) => getComputedStyle(element).getPropertyValue("--split").trim())).toBe("100%");
});

test("signing in needs the privacy text agreed to, and the browser remembers it", async ({ page, context, authProxy }) => {
  // An agreement to an older text does not count.
  await context.addCookies([{ name: AGREED.name, value: "2020-01-01", url: authProxy.origin }]);
  await page.goto(`${authProxy.origin}/sign-in`);
  const card = page.getByRole("region", { name: "Sign in to Refactra" });
  const tick = card.getByRole("checkbox", { name: "I agree to Refactra’s privacy and data terms" });
  const blocked = card.getByRole("button", { name: "Sign in with GitHub" });
  const link = card.getByRole("link", { name: "Sign in with GitHub" });
  await expect(tick).not.toBeChecked();
  await expect(blocked).toHaveAttribute("aria-disabled", "true");
  await expect(link).toHaveCount(0);
  // Playwright waits for an enabled button; a person can still press this one, and is told what is missing.
  await expect(async () => {
    await blocked.click({ force: true });
    await expect(card.getByRole("alert")).toHaveText("Tick this box to sign in.", { timeout: 500 });
  }).toPass();
  await expect(tick).toBeFocused();
  expect(new URL(page.url()).pathname).toBe("/sign-in");
  await tick.check();
  await expect(card.getByRole("alert")).toHaveCount(0);
  await expect(link).toHaveAttribute("href", "/api/v1/auth/github/login");
  await tick.uncheck();
  await expect(link).toHaveCount(0);
  await tick.check();
  await expect(link).toBeVisible();
  // Still ticked after a visit to another page, and in the page as the server sends it.
  await page.getByRole("link", { name: "Privacy", exact: true }).click();
  await page.getByRole("region", { name: "GitHub account" }).getByRole("link", { name: "Sign in" }).click();
  await expect(tick).toBeChecked();
  await expect(link).toHaveAttribute("href", "/api/v1/auth/github/login?next=%2Fprivacy");
  expect(await (await page.request.get(`${authProxy.origin}/sign-in`)).text()).toContain('href="/api/v1/auth/github/login"');
});

test("a tick made while the page is still loading counts", async ({ page, authProxy }) => {
  const scripts = Promise.withResolvers<void>();
  await page.route("**/_next/static/**/*.js", async (route) => { await scripts.promise; await route.continue(); });
  await page.goto(`${authProxy.origin}/sign-in`, { waitUntil: "commit" });
  await page.getByRole("checkbox").check();
  scripts.resolve();
  await expect(page.getByRole("link", { name: "Sign in with GitHub" })).toBeVisible();
  await expect(page.getByRole("checkbox")).toBeChecked();
});

for (const [name, width, height] of [["desktop", 1280, 800], ["phone", 390, 844]] as const) {
  test(`the privacy text opens over the sign-in page and shares its tick on ${name}`, async ({ page, authProxy }, testInfo) => {
    await page.setViewportSize({ width, height });
    authProxy.capabilities = { run_retention_days: 90 };
    await page.goto(`${authProxy.origin}/sign-in`).finally(() => { authProxy.capabilities = null; });
    const terms = page.getByRole("link", { name: "privacy and data terms" });
    const dialog = page.getByRole("dialog", { name: "Privacy and data terms" });
    const onPage = page.locator(".agreement").getByRole("checkbox", { includeHidden: true });
    const inBox = dialog.getByRole("checkbox", { name: "I agree to Refactra’s privacy and data terms" });
    // Before the page's scripts run, the link opens the Privacy page instead.
    await page.waitForLoadState("networkidle");
    await terms.click();
    await expect(dialog).toBeVisible();
    expect(page.url()).toBe(`${authProxy.origin}/sign-in`);
    await expect(dialog).toContainText("Refactra deletes this content 90 days after");
    await expect(dialog).toContainText("Deletion permanently clears your saved run content");
    // The tick comes after the text.
    await expect(inBox).not.toBeInViewport();
    await page.screenshot({ path: testInfo.outputPath(`privacy-box-${name}.png`) });
    await inBox.check();
    await expect(inBox).toBeInViewport({ ratio: 1 });
    await expect(onPage).toBeChecked();
    expect(await dialog.evaluate((box) => box.scrollWidth <= box.clientWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`privacy-box-end-${name}.png`) });
    await dialog.getByRole("button", { name: "Done" }).click();
    await expect(dialog).toBeHidden();
    await expect(terms).toBeFocused();
    await expect(page.getByRole("link", { name: "Sign in with GitHub" })).toBeVisible();
    // The page's own tick shows in the box as well, and Escape or a click beside the box closes it.
    await onPage.uncheck();
    await terms.click();
    await expect(inBox).not.toBeChecked();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await terms.click();
    await expect(dialog).toBeVisible();
    await page.mouse.click(4, height / 2);
    await expect(dialog).toBeHidden();
  });
}

test("only same-site return paths are passed on to GitHub sign-in", async ({ page, context, authProxy }) => {
  await context.addCookies([{ ...AGREED, url: authProxy.origin }]);
  await page.goto(`${authProxy.origin}/sign-in?next=${encodeURIComponent("/runs/abc?tab=plan")}`);
  await expect(page.getByRole("link", { name: "Sign in with GitHub" }))
    .toHaveAttribute("href", `/api/v1/auth/github/login?next=${encodeURIComponent("/runs/abc?tab=plan")}`);
  for (const invalid of ["//outside.example/", "/history\n"]) {
    await page.goto(`${authProxy.origin}/sign-in?next=${encodeURIComponent(invalid)}`);
    await expect(page.getByRole("link", { name: "Sign in with GitHub" })).toHaveAttribute("href", "/api/v1/auth/github/login");
  }
});

test("a signed-in visitor on the sign-in page goes on to the requested page", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.goto(`${authProxy.origin}/sign-in?next=%2Fhistory`);
  await expect(page).toHaveURL(`${authProxy.origin}/history`);
});

test("an expired session cookie still ends on the sign-in page with the return path", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin, "expired-session");
  await page.goto(`${authProxy.origin}/history`);
  await expect(page).toHaveURL(`${authProxy.origin}/sign-in?next=%2Fhistory`);
  expect(authProxy.calls.some((call) => call.url.startsWith("/api/v1/runs"))).toBe(false);
});

test("the waitlist page needs a session and sends invited users to the workspace", async ({ page, context, authProxy }) => {
  await page.goto(`${authProxy.origin}/waitlist`);
  await expect(page).toHaveURL(`${authProxy.origin}/sign-in?next=%2Fwaitlist`);
  await signIn(context, authProxy.origin);
  await page.goto(`${authProxy.origin}/waitlist`);
  await expect(page).toHaveURL(`${authProxy.origin}/`);
  await expect(page.getByRole("heading", { name: "Workspace" })).toBeVisible();
});

test("a waitlist review link opens a confirmation before access changes", async ({ page, context, authProxy }, testInfo) => {
  const target = "/waitlist/review?user=42&decision=approve";
  await page.goto(`${authProxy.origin}${target}`);
  await expect(page).toHaveURL(`${authProxy.origin}/sign-in?next=${encodeURIComponent(target)}`);
  await signIn(context, authProxy.origin);
  const entry = { github_login: "octocat", requested_at: "2026-12-03T12:00:00Z", status: "waitlisted" };
  const decisions: unknown[] = [];
  await page.route("**/api/v1/waitlist/42/review", async (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: entry });
    decisions.push(route.request().postDataJSON());
    expect(route.request().headers()["x-refactra-csrf"]).toBe("1");
    await route.fulfill({
      json: {
        ...entry, status: "invited", invitation_attempt: decisions.length,
        invitation_delivery: decisions.length === 1 ? "failed" : "sent",
      },
    });
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${authProxy.origin}${target}`);
  await expect(page.getByRole("heading", { name: "Review access request" })).toBeVisible();
  await expect(page.getByText("@octocat")).toBeVisible();
  expect(decisions).toEqual([]);
  await page.screenshot({ path: testInfo.outputPath("waitlist-review-desktop.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("waitlist-review-mobile.png") });
  await page.getByRole("button", { name: "Approve access" }).click();
  await expect(page.getByRole("heading", { name: "Invitation email failed" })).toHaveCSS("color", "rgb(248, 81, 73)");
  expect(decisions).toEqual([{ decision: "approve", requested_at: entry.requested_at }]);
  await expect(page.getByText("Workspace access is approved.")).toBeVisible();
  await expect(page.getByRole("alert").filter({ hasText: "You can retry sending the sign-in email." }))
    .toHaveCSS("color", "rgb(255, 161, 152)");
  await page.screenshot({ path: testInfo.outputPath("waitlist-invitation-retry-mobile.png") });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.screenshot({ path: testInfo.outputPath("waitlist-invitation-retry-desktop.png") });
  await page.getByRole("button", { name: "Retry invitation email" }).click();
  await expect(page.getByRole("heading", { name: "Access approved" })).toBeVisible();
  await expect(page.getByText("Invitation email sent.", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry invitation email" })).toHaveCount(0);
  expect(decisions[1]).toEqual({
    decision: "retry_email", requested_at: entry.requested_at, invitation_attempt: 1,
  });
});

for (const [access, heading] of [
  ["waitlisted", "You're on the waitlist"],
  ["unlisted", "The waitlist is full"],
  ["denied", "Your account does not have access"],
]) {
  test(`the ${access} state explains access and links to deletion`, async ({ page, context, authProxy }, testInfo) => {
    await signIn(context, authProxy.origin);
    await page.route("**/api/v1/auth/session", (route) => route.fulfill({
      json: { authenticated: true, user: { user_id: 778, login: "fixture-user" }, access },
    }));
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${authProxy.origin}/runs/367dfc44-100b-4af2-9ed7-ddf97ae24d52`);
    await expect(page).toHaveURL(`${authProxy.origin}/waitlist`);
    await expect(page.getByRole("heading", { name: heading })).toBeVisible();
    await expect(page.getByRole("link", { name: "delete your account and data" })).toHaveAttribute("href", "/privacy");
    await page.screenshot({ path: testInfo.outputPath(`waitlist-${access}-desktop.png`), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`waitlist-${access}-mobile.png`), fullPage: true });
  });
}
