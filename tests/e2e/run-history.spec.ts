import { RUN_HISTORY, RUN_ID, test, expect } from "../fixtures/auth-proxy";

test.beforeEach(async ({ authProxy }) => { authProxy.calls.length = 0; });

async function signIn(context: import("@playwright/test").BrowserContext, origin: string) {
  await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: origin, httpOnly: true }]);
}

test("signed-out visitors are sent to sign in and no runs are requested", async ({ page, authProxy }) => {
  await page.goto(`${authProxy.origin}/history`);
  await expect(page).toHaveURL(`${authProxy.origin}/sign-in?next=%2Fhistory`);
  expect(authProxy.calls.some((call) => call.url.startsWith("/api/v1/runs"))).toBe(false);
});

test("the history lists runs with their stage, PR link and details", async ({ page, context, authProxy }, testInfo) => {
  await signIn(context, authProxy.origin);
  await page.setViewportSize({ width: 1280, height: 1000 });
  await page.goto(authProxy.origin);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "History" }).click();
  await expect(page).toHaveURL(/\/history$/);
  const published = page.getByRole("article", { name: `Run ${RUN_ID}` });
  await expect(published.getByText("fixture/example")).toBeVisible();
  await expect(published.getByText("Extract the cart calculation")).toBeVisible();
  await expect(published.getByText("Published", { exact: true })).toBeVisible();
  await expect(published.getByRole("link", { name: "Draft PR #7" }))
    .toHaveAttribute("href", "https://github.com/fixture/example/pull/7");
  await expect(published.getByText("$0.0421")).toBeVisible();
  await expect(published.getByText("aaaaaaa", { exact: true })).toBeVisible();
  await expect(published.getByRole("button", { name: "Copy full run" })).toBeVisible();
  const failed = page.getByRole("article", { name: `Run ${RUN_HISTORY.runs[1].run_id}` });
  await expect(failed.getByText("Repository 1001132861")).toBeVisible();
  await expect(failed.getByText("Failed", { exact: true })).toBeVisible();
  await expect(failed.getByText("Candidate validation failed.", { exact: false })).toBeVisible();
  // The workspace sidebar asked for three recent runs; the History page asks for a full page.
  expect(authProxy.calls.some((call) => call.url === "/api/v1/runs?limit=20")).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("history-desktop.png"), fullPage: true });
});

test("search sends the query and pages load more runs", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  const requests: string[] = [];
  await page.route("**/api/v1/runs?*", (route) => {
    const url = new URL(route.request().url());
    requests.push(url.search);
    const first = !url.searchParams.has("cursor");
    return route.fulfill({ json: {
      runs: [{ ...RUN_HISTORY.runs[first ? 0 : 1] }],
      next_cursor: first ? "next-page" : null,
    } });
  });
  await page.goto(`${authProxy.origin}/history`);
  await page.getByLabel("Search tasks and repositories").fill("  cart ");
  await page.getByRole("button", { name: "Search" }).click();
  await expect.poll(() => requests.at(-1)).toBe("?limit=20&q=cart");
  await page.getByRole("button", { name: "Load more" }).click();
  await expect(page.getByRole("article")).toHaveCount(2);
  expect(requests.at(-1)).toBe("?limit=20&q=cart&cursor=next-page");
  await expect(page.getByRole("button", { name: "Load more" })).toHaveCount(0);
});

test("History restores bookmark filters and clears them without carrying over the cursor", async ({ page, context, authProxy }, testInfo) => {
  await signIn(context, authProxy.origin);
  const calls: URLSearchParams[] = [];
  await page.route("**/api/v1/runs?*", (route) => {
    const params = new URL(route.request().url()).searchParams;
    calls.push(params);
    const failed = { ...RUN_HISTORY.runs[1], repository_full_name: "fixture/example", base_branch: "feature/cart" };
    const empty = params.has("cursor") || params.get("repository") === "42";
    const matches = params.has("status") ? [failed] : RUN_HISTORY.runs;
    return route.fulfill({ json: { runs: empty ? [] : matches, next_cursor: empty ? null : "next-page" } });
  });
  await page.setViewportSize({ width: 1280, height: 840 });
  await page.goto(`${authProxy.origin}/history?repository=1001132861&branch=feature%2Fcart&status=failed`);
  const repository = page.getByRole("combobox", { name: "Repository", exact: true });
  await expect(repository).toHaveValue("1001132861");
  const branch = page.getByRole("combobox", { name: "Branch", exact: true });
  await expect(branch).toHaveValue("feature/cart");
  await expect(branch.locator("option")).toHaveText(["All branches", "feature/cart (1)", "main (1)"]);
  await expect(page.getByRole("button", { name: "Failed", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => calls.at(-1)?.get("status")).toBe("failed");
  await expect(page.getByRole("article")).toHaveCount(1);
  await page.screenshot({ path: testInfo.outputPath("history-filters-desktop.png"), fullPage: true, animations: "disabled" });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("history-filters-mobile.png"), fullPage: true, animations: "disabled" });

  await page.getByRole("button", { name: "Load more" }).click();
  await expect.poll(() => calls.at(-1)?.get("cursor")).toBe("next-page");
  expect(calls.at(-1)?.get("branch")).toBe("feature/cart");
  await repository.selectOption("42");
  await expect(branch).toHaveValue("");
  await expect.poll(() => calls.at(-1)?.get("repository")).toBe("42");
  expect(calls.at(-1)?.has("cursor")).toBe(false);
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(page).toHaveURL(`${authProxy.origin}/history`);
  await expect.poll(() => calls.at(-1)?.toString()).toBe("limit=20");
});

test("switching History categories keeps the previous results visible until the new ones arrive", async ({ page, context, authProxy }, testInfo) => {
  await signIn(context, authProxy.origin);
  await page.setViewportSize({ width: 390, height: 844 });
  const needsYou = Promise.withResolvers<void>();
  const published = Promise.withResolvers<void>();
  await page.route("**/api/v1/runs?*", async (route) => {
    const status = new URL(route.request().url()).searchParams.get("status");
    if (status === "needs_you") await needsYou.promise;
    if (status === "published") await published.promise;
    const runs = status === "needs_you" ? [] : status === "published" ? RUN_HISTORY.runs.slice(0, 1) : RUN_HISTORY.runs;
    await route.fulfill({ json: { runs, next_cursor: null } });
  });
  await page.goto(`${authProxy.origin}/history`);
  const history = page.getByRole("region", { name: "Your runs" });
  const categories = history.getByRole("group", { name: "Filter by status" });
  try {
    await expect(history.getByRole("article")).toHaveCount(2);
    // The results block (the day-grouped timeline) must not move while new results load.
    const results = history.locator(".history-results");
    await results.evaluate(async (block) => {
      await Promise.all(block.getAnimations({ subtree: true }).map((animation) => animation.finished));
    });
    const top = (await results.boundingBox())?.y;
    await categories.getByRole("button", { name: "Needs you" }).click();
    await expect(categories.getByRole("button", { name: "Needs you" })).toHaveAttribute("aria-pressed", "true");
    await expect(history.getByRole("article")).toHaveCount(2);
    await expect(history.locator(".history-skeleton")).toHaveCount(0);
    await expect(history.getByText("Updating results…")).toBeVisible();
    expect((await results.boundingBox())?.y).toBe(top);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath("history-filters-pending-mobile.png"), fullPage: true });
    await page.setViewportSize({ width: 1280, height: 840 });
    await page.screenshot({ path: testInfo.outputPath("history-filters-pending-desktop.png"), fullPage: true });
    needsYou.resolve();

    const empty = history.getByText("No runs match these filters.");
    await expect(empty).toBeVisible();
    await expect(empty).toHaveCSS("animation-name", "appear");
    await categories.getByRole("button", { name: "Published" }).click();
    await expect(empty).toBeVisible();
    await expect(history.locator(".history-skeleton")).toHaveCount(0);
    published.resolve();

    await expect(history.getByRole("article")).toHaveCount(1);
    await expect(history.getByText("Updating results…")).toHaveCount(0);
    await expect(results).toHaveCSS("animation-name", "appear");
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expect(results).toHaveCSS("animation-name", "none");
    await expect(categories.getByRole("button", { name: "Published" })).toHaveCSS("transition-duration", "0s");
  } finally {
    needsYou.resolve();
    published.resolve();
  }
});

test("an empty history points to the workspace and stays usable on mobile", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/v1/runs?*", (route) => route.fulfill({ json: { runs: [], next_cursor: null } }));
  await page.goto(`${authProxy.origin}/history`);
  await expect(page.getByRole("link", { name: "Start one in the workspace." })).toHaveAttribute("href", "/");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("the proxy forwards history reads with only the session cookie", async ({ authProxy, request }) => {
  const response = await request.get(`${authProxy.origin}/api/v1/runs?limit=5&q=cart`, {
    headers: { Cookie: "refactra_session=fixture-session; analytics=private", Authorization: "Bearer must-not-pass" },
  });
  expect(response.status()).toBe(200);
  expect(response.headers()["cache-control"]).toBe("no-store");
  expect(authProxy.calls[0].url).toBe("/api/v1/runs?limit=5&q=cart");
  expect(authProxy.calls[0].headers.cookie).toBe("refactra_session=fixture-session");
  expect(authProxy.calls[0].headers.authorization).toBeUndefined();

  const facets = await request.get(`${authProxy.origin}/api/v1/history/facets`, {
    headers: { Cookie: "refactra_session=fixture-session; analytics=private", Authorization: "Bearer must-not-pass" },
  });
  expect(facets.status()).toBe(200);
  expect(facets.headers()["cache-control"]).toBe("no-store");
  expect(authProxy.calls[1].headers.cookie).toBe("refactra_session=fixture-session");
  expect(authProxy.calls[1].headers.authorization).toBeUndefined();
});

test("the workspace sidebar shows recent runs and explains the daily allowance", async ({ page, context, authProxy }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(context, authProxy.origin);
  await page.goto(authProxy.origin);
  const allowance = page.getByRole("region", { name: "Your allowance" });
  await expect(allowance.getByText("2 of 5")).toBeVisible();
  await expect(allowance.getByText("$0.40 of $3.00")).toBeVisible();
  const countNote = allowance.getByText("Failed runs count toward the daily limit.", { exact: true });
  await expect(countNote).toBeVisible();
  const recent = page.getByRole("region", { name: "Recent runs" });
  await expect(recent.getByText("Extract the cart calculation")).toBeVisible();
  await expect(recent.getByRole("link", { name: "View all" })).toHaveAttribute("href", "/history");
  await allowance.screenshot({ path: testInfo.outputPath("allowance-desktop.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(countNote).toBeVisible();
  await allowance.screenshot({ path: testInfo.outputPath("allowance-phone.png") });
});

test.describe("in Tbilisi", () => {
  test.use({ timezoneId: "Asia/Tbilisi", locale: "en-GB" });

  test("the allowance says when the limits reset in the viewer's time", async ({ page, context, authProxy }) => {
    await signIn(context, authProxy.origin);
    await page.goto(authProxy.origin);
    const allowance = page.getByRole("region", { name: "Your allowance" });
    // Midnight UTC is 04:00 in Tbilisi.
    await expect(allowance.getByText("Runs reset daily at 04:00 your time. The monthly allowance renews on 1 Dec."))
      .toBeVisible();
  });
});

test("the proxy forwards usage reads with only the session cookie", async ({ authProxy, request }) => {
  const response = await request.get(`${authProxy.origin}/api/v1/usage`, {
    headers: { Cookie: "refactra_session=fixture-session; analytics=private" },
  });
  expect(response.status()).toBe(200);
  expect(response.headers()["cache-control"]).toBe("no-store");
  expect(authProxy.calls[0].headers.cookie).toBe("refactra_session=fixture-session");
});
