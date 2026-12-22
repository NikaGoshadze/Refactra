import { RUN_HISTORY, RUN_ID, chooseRepository, repositoryCard, test, expect } from "../fixtures/auth-proxy";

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

test("an empty history says so and stays usable on mobile", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/v1/runs?*", (route) => route.fulfill({ json: { runs: [], next_cursor: null } }));
  await page.goto(`${authProxy.origin}/history`);
  await expect(page.locator(".history-results")).toHaveText("No runs yet.");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

for (const [name, width, height] of [["desktop", 1280, 800], ["phone", 390, 844]] as const) {
  test(`History keeps its frame and footer still while it loads on ${name}`, async ({ page, context, authProxy }) => {
    await signIn(context, authProxy.origin);
    await page.setViewportSize({ width, height });
    const session = Promise.withResolvers<void>();
    const facets = Promise.withResolvers<void>();
    const runs = Promise.withResolvers<void>();
    await page.route("**/api/v1/auth/session", async (route) => { await session.promise; await route.continue(); });
    await page.route("**/api/v1/history/facets", async (route) => { await facets.promise; await route.continue(); });
    await page.route("**/api/v1/runs?*", async (route) => { await runs.promise; await route.fulfill({ json: { runs: [], next_cursor: null } }); });
    await page.goto(`${authProxy.origin}/history`);
    await page.evaluate(() => document.fonts.ready.then(() => undefined));
    const places = () => page.locator(".brand, .topnav, h1, h2, .history-search, .history-filters, .history-filters > *, footer").evaluateAll((items) =>
      items.map((item) => { const box = item.getBoundingClientRect(); return [item.className || item.tagName, box.x, box.y, box.width, box.height].join(" "); }));
    await expect(page.locator(".history-skeleton")).toBeVisible();
    const before = await places();
    const footer = await page.locator("footer").boundingBox();
    expect(footer!.y + footer!.height).toBeCloseTo(height, 0);
    session.resolve();
    await expect(page.locator(".account-menu")).toBeVisible();
    expect(await places()).toEqual(before);
    facets.resolve();
    await expect(page.locator(".history-filters select").first()).toBeEnabled();
    expect(await places()).toEqual(before);
    runs.resolve();
    await expect(page.locator(".history-results")).toHaveText("No runs yet.");
    expect(await places()).toEqual(before);
  });
}

test("History shows the remembered list at once and refreshes it quietly", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  let answer = { hold: Promise.resolve(), runs: RUN_HISTORY.runs, status: 200 };
  const requests: string[] = [];
  await page.route("**/api/v1/runs?*", async (route) => {
    const { search } = new URL(route.request().url());
    if (!search.startsWith("?limit=20")) return route.continue();
    requests.push(search);
    const { hold, runs, status } = answer;
    await hold;
    return route.fulfill(status === 200 ? { json: { runs, next_cursor: null } }
      : { status, json: { error: { code: "unavailable", message: "Could not load your runs." } } });
  });
  const nav = page.getByRole("navigation", { name: "Main" });
  const rows = page.getByRole("article");
  await page.goto(`${authProxy.origin}/history`);
  await expect(rows).toHaveCount(2);

  // The Workspace address can carry a similar task; its repository is not a History filter.
  await page.goto(`${authProxy.origin}/?repository=1001132861&branch=main`);
  await nav.getByRole("link", { name: "History" }).click();
  await expect(rows).toHaveCount(2);
  expect(requests.at(-1)).toBe("?limit=20");

  const fresh = Promise.withResolvers<void>();
  answer = { hold: fresh.promise, runs: RUN_HISTORY.runs.slice(0, 1), status: 200 };
  await nav.getByRole("link", { name: "Workspace" }).click();
  await expect(page.getByRole("heading", { name: "Workspace", level: 1 })).toBeVisible();
  const seen = requests.length;
  await nav.getByRole("link", { name: "History" }).click();
  await expect(rows).toHaveCount(2);
  await expect(page.locator(".history-skeleton")).toHaveCount(0);
  await expect(page.getByText("Updating results…")).toHaveCount(0);
  await expect(page.locator(".history-results")).toHaveCSS("animation-name", "none");
  await expect.poll(() => requests.length).toBe(seen + 1);
  fresh.resolve();
  await expect(rows).toHaveCount(1);

  answer = { hold: Promise.resolve(), runs: [], status: 503 };
  await nav.getByRole("link", { name: "Workspace" }).click();
  await expect(page.getByRole("heading", { name: "Workspace", level: 1 })).toBeVisible();
  await nav.getByRole("link", { name: "History" }).click();
  await expect(page.getByRole("region", { name: "Your runs" }).getByRole("alert"))
    .toHaveText("Could not load your runs. Showing the runs loaded earlier.");
  await expect(rows).toHaveCount(1);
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

test("a submitted run shows in Recent runs at once and stays current with the allowance", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.clock.install();
  let runs: unknown[] = [];
  let usage = { runs_today: 2, daily_run_limit: 5, month_cost_usd: "0.40", monthly_limit_usd: "3.00" };
  let usageDelay = 0;
  let reads = 0;
  const submitted = { ...RUN_HISTORY.runs[1], run_id: RUN_ID, task_summary: "Split the invoice function", stop_reason: null, plan_revisions: 0 };
  await page.route("**/api/v1/capabilities", (route) => route.fulfill({ json: { repository_analysis_enabled: true } }));
  await page.route("**/api/v1/usage", async (route) => {
    if (usageDelay) await new Promise((resolve) => setTimeout(resolve, usageDelay));
    await route.fulfill({ json: usage });
  });
  await page.route("**/api/v1/runs?limit=3", (route) => { reads += 1; return route.fulfill({ json: { runs, next_cursor: null } }); });
  const accepted = Promise.withResolvers<void>();
  await page.route("**/api/v1/runs", async (route) => {
    await accepted.promise;
    runs = [{ ...submitted, stage: "analyzing" }];
    usage = { ...usage, runs_today: 3 };
    await route.fulfill({ status: 202, json: { run_id: RUN_ID, base_branch: "main", base_sha: "a".repeat(40) } });
  });
  const recent = page.getByRole("region", { name: "Recent runs" });
  const allowance = page.getByRole("region", { name: "Your allowance" });
  await page.goto(authProxy.origin);
  await expect(recent.getByText("No runs yet.", { exact: false })).toBeVisible();
  await expect(allowance.getByText("2 of 5")).toBeVisible();

  // Leave through the logo before the API answers: the run still starts and still shows.
  await chooseRepository(page);
  await page.getByLabel("What would you like to refactor?").fill("Split the invoice function");
  await page.getByRole("button", { name: "Generate plan" }).click();
  await expect(page.getByRole("button", { name: "Starting…" })).toBeVisible();
  await page.getByRole("link", { name: "Refactra home" }).click();
  await expect(page.getByRole("heading", { name: "Choose a repository" })).toBeVisible();
  accepted.resolve();
  await expect(recent.getByText("Split the invoice function")).toBeVisible();
  await expect(recent.getByText("Analyzing")).toBeVisible();
  await expect(allowance.getByText("3 of 5")).toBeVisible();
  // A late answer to the first visit does not bring the repository or the run panel back.
  await expect(page.getByRole("heading", { name: "Choose a repository" })).toBeVisible();

  // While it moves, the list follows it. The slower allowance still arrives when the run settles.
  runs = [{ ...submitted, stage: "plan_ready", plan_revisions: 1 }];
  usage = { ...usage, month_cost_usd: "0.45" };
  usageDelay = 300;
  await page.clock.runFor(5100);
  await expect(recent.getByText("Plan ready for review")).toBeVisible();
  await expect(allowance.getByText("$0.45 of $3.00")).toBeVisible();

  // Nothing is moving any more, so nothing more is requested until the user returns to the tab.
  const settled = reads;
  await page.clock.runFor(60000);
  expect(reads).toBe(settled);
  runs = [{ ...submitted, stage: "failed" }];
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(recent.getByText("Failed")).toBeVisible();
});

test("recent runs that cannot be loaded are tried again instead of looking empty", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.clock.install();
  let failing = true;
  await page.route("**/api/v1/runs?limit=3", (route) => failing ? route.fulfill({ status: 503, json: {} }) : route.fulfill({ json: RUN_HISTORY }));
  await page.goto(authProxy.origin);
  const recent = page.getByRole("region", { name: "Recent runs" });
  await expect(page.getByRole("region", { name: "Your allowance" })).toBeVisible();
  await expect(recent.locator(".skeleton-list")).toBeVisible();
  await expect(recent.getByText("No runs yet.", { exact: false })).toHaveCount(0);
  failing = false;
  await page.clock.runFor(8000);
  await expect(recent.getByText("Extract the cart calculation")).toBeVisible();
});

test("History follows a moving run, with every loaded page, and stops when it settles", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.clock.install();
  let stage = "generating";
  const requests: string[] = [];
  const all = () => Array.from({ length: 25 }, (_, index) => ({
    ...RUN_HISTORY.runs[0], run_id: `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
    task_summary: `Task ${index + 1}`, ...(index ? {} : { stage, pull_request: null }),
  }));
  await page.route("**/api/v1/runs?*", (route) => {
    const url = new URL(route.request().url());
    requests.push(url.search);
    const start = url.searchParams.has("cursor") ? 20 : 0;
    const end = start + Number(url.searchParams.get("limit"));
    return route.fulfill({ json: { runs: all().slice(start, end), next_cursor: end < 25 ? "next-page" : null } });
  });
  await page.goto(`${authProxy.origin}/history`);
  const rows = page.getByRole("article");
  await expect(rows).toHaveCount(20);
  await page.getByRole("button", { name: "Load more" }).click();
  await expect(rows).toHaveCount(25);
  await expect(rows.first().getByText("Generating and validating")).toBeVisible();
  stage = "ready_to_publish";
  await page.clock.runFor(5100);
  await expect(rows.first().getByText("Ready to publish")).toBeVisible();
  await expect(rows).toHaveCount(25);
  expect(requests.at(-1)).toBe("?limit=25");
  await expect(page.getByText("Updating results…")).toHaveCount(0);
  const settled = requests.length;
  await page.clock.runFor(60000);
  expect(requests.length).toBe(settled);
});

test("the logo and the Workspace link start the Workspace over", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.setViewportSize({ width: 390, height: 600 });
  await page.route("**/api/v1/capabilities", (route) => route.fulfill({ json: { repository_analysis_enabled: true } }));
  const choose = page.getByRole("heading", { name: "Choose a repository" });
  const logo = page.getByRole("link", { name: "Refactra home" });
  const workspace = page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Workspace" });
  await page.goto(authProxy.origin);
  for (const link of [logo, workspace]) {
    await chooseRepository(page);
    await page.getByLabel("What would you like to refactor?").fill("Half a thought");
    await page.evaluate(() => window.scrollTo(0, 200));
    // Follow the link from where the user is, as a keyboard user would.
    await link.evaluate((item: HTMLElement) => item.click());
    await expect(choose).toBeVisible();
    await expect(repositoryCard(page).getByRole("list", { name: "Your repositories" })).toBeVisible();
    await expect(page.getByLabel("What would you like to refactor?")).toHaveCount(0);
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  }
  // A "similar task" address chooses a repository; the logo clears that too, and it does not come back.
  await page.goto(`${authProxy.origin}/?repository=1001132861&branch=main&task=Again`);
  await expect(page.getByLabel("What would you like to refactor?")).toHaveValue("Again");
  await logo.click();
  await expect(page).toHaveURL(`${authProxy.origin}/`);
  await expect(choose).toBeVisible();
  await page.waitForTimeout(300);
  await expect(choose).toBeVisible();
  await expect(page.locator(".nav-loading")).toHaveCount(0);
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
