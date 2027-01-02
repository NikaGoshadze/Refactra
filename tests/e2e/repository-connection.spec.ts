import { USER_REPOSITORIES, chooseRepository, repositoryCard, signOut, test, expect } from "../fixtures/auth-proxy";

const metadata = {
  repository_id: 1001132861, full_name: "fixture/example", default_branch: "main", access: "read-only",
  branches: ["feature/cart", "main"], branches_truncated: false,
};
const listUrl = "**/api/v1/user/repositories";
const repositoryUrl = "**/api/v1/repositories/1001132861";

test.beforeEach(async ({ page, authProxy }) => {
  authProxy.calls.length = 0;
  await page.route("**/api/v1/capabilities", (route) => route.fulfill({ json: { mock_enabled: true } }));
});

async function signIn(context: import("@playwright/test").BrowserContext, origin: string) {
  await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: origin, httpOnly: true }]);
}

function repositoryList(page: import("@playwright/test").Page) {
  return repositoryCard(page).getByRole("list", { name: "Your repositories" });
}

test("signed-out visitors are sent to sign in and nothing is requested", async ({ page, authProxy }) => {
  await page.goto(authProxy.origin);
  await expect(page).toHaveURL(`${authProxy.origin}/sign-in`);
  await expect(page.getByRole("heading", { name: "Sign in to Refactra" })).toBeVisible();
  expect(authProxy.calls.some((call) => call.url.includes("repositor"))).toBe(false);
});

test("a signed-in user picks a writable repository and sign-out clears it", async ({ page, context, authProxy }, testInfo) => {
  await signIn(context, authProxy.origin);
  await page.setViewportSize({ width: 1280, height: 1000 });
  await page.goto(authProxy.origin);
  const card = repositoryCard(page);
  await expect(card.getByRole("heading", { name: "Choose a repository" })).toBeVisible();
  const rows = repositoryList(page).getByRole("button");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("fixture/example");
  await expect(rows.nth(1)).toContainText("Read-only");
  await expect(rows.nth(1)).toBeDisabled();
  await expect(card.getByRole("link", { name: "Install on more repositories" }))
    .toHaveAttribute("href", USER_REPOSITORIES.install_url);
  await expect(card.getByRole("link", { name: "Manage which fixture repositories Refactra can access" }))
    .toHaveAttribute("href", "https://github.com/settings/installations/7");
  await chooseRepository(page);
  await expect(card.getByRole("heading", { name: "fixture/example" })).toBeVisible();
  await expect(card.getByText("default branch main", { exact: false })).toBeVisible();
  await expect(page.getByRole("region", { name: "Describe the change" })).toBeVisible();
  expect(authProxy.calls.filter((call) => call.url === "/api/v1/repositories/1001132861")).toHaveLength(1);
  expect(await page.evaluate(() => document.cookie)).not.toContain("refactra_session");
  await page.screenshot({ path: testInfo.outputPath("repository-desktop.png"), fullPage: true });
  await signOut(page);
  await expect(page).toHaveURL(`${authProxy.origin}/sign-in`);
  await expect(page.getByText("fixture/example", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Describe the change" })).toHaveCount(0);
});

test("a repository checked once in this tab opens again without waiting", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.goto(authProxy.origin);
  await chooseRepository(page);
  await repositoryCard(page).getByRole("button", { name: "Change" }).click();
  let checks = 0;
  await page.route(repositoryUrl, async (route) => {
    checks += 1;
    await new Promise((resolve) => setTimeout(resolve, 3000));
    await route.fulfill({ json: metadata });
  });
  await repositoryList(page).getByRole("button", { name: /^fixture\/example/ }).click();
  // The earlier result shows at once while a fresh check runs quietly.
  await expect(repositoryCard(page).getByText("Write access verified", { exact: false })).toBeVisible({ timeout: 1000 });
  await expect.poll(() => checks).toBe(1);
});

test("the filter narrows the repository list", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.goto(authProxy.origin);
  await repositoryCard(page).getByLabel("Filter repositories").fill("READ");
  await expect(repositoryList(page).getByRole("button")).toHaveCount(1);
  await expect(repositoryList(page).getByRole("button")).toContainText("fixture/read-only");
  await repositoryCard(page).getByLabel("Filter repositories").fill("nothing-matches");
  await expect(repositoryCard(page).getByText("No repository matches", { exact: false })).toBeVisible();
});

test("a failed list can be retried and the page stays usable on mobile", async ({ page, context, authProxy }, testInfo) => {
  await signIn(context, authProxy.origin);
  await page.setViewportSize({ width: 390, height: 844 });
  let attempts = 0;
  await page.route(listUrl, (route) => ++attempts === 1
    ? route.fulfill({ status: 502, json: { error: { message: "Your repositories could not be loaded from GitHub. Try again." } } })
    : route.fulfill({ json: USER_REPOSITORIES }));
  await page.goto(authProxy.origin);
  const card = repositoryCard(page);
  await expect(card.getByRole("alert")).toHaveText("Your repositories could not be loaded from GitHub. Try again.");
  await card.getByRole("button", { name: "Try again" }).click();
  await expect(repositoryList(page).getByRole("button")).toHaveCount(2);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("repository-mobile.png"), fullPage: true });
});

test("users without usable repositories are pointed to the install link", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.route(listUrl, (route) => route.fulfill({ json: { ...USER_REPOSITORIES, installations: [], repositories: [] } }));
  await page.goto(authProxy.origin);
  const card = repositoryCard(page);
  await expect(card.getByRole("heading", { name: "Install Refactra on a repository" })).toBeVisible();
  await expect(repositoryList(page)).toHaveCount(0);
  await expect(card.getByRole("link", { name: "Install on GitHub" })).toHaveAttribute("href", USER_REPOSITORIES.install_url);
});

test("a remembered repository whose access was revoked shows the refusal", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.goto(authProxy.origin);
  await chooseRepository(page);
  const card = repositoryCard(page);
  await card.getByRole("button", { name: "Change" }).click();
  await page.route(repositoryUrl, (route) => route.fulfill({
    status: 403, json: { error: { message: "You no longer have write access to this repository." } },
  }));
  await repositoryList(page).getByRole("button", { name: /^fixture\/example/ }).click();
  await expect(card.getByRole("alert")).toHaveText("You no longer have write access to this repository.");
  await expect(card.getByText("Write access verified", { exact: false })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Describe the change" })).toHaveCount(0);
});

test("an access result older than five minutes is checked again before it shows", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.clock.install();
  await page.goto(authProxy.origin);
  await chooseRepository(page);
  const card = repositoryCard(page);
  await card.getByRole("button", { name: "Change" }).click();
  await page.clock.fastForward("06:00");
  let release = () => {};
  await page.route(repositoryUrl, async (route) => {
    await new Promise<void>((resolve) => { release = resolve; });
    await route.fulfill({ json: metadata });
  });
  await repositoryList(page).getByRole("button", { name: /^fixture\/example/ }).click();
  await page.waitForTimeout(500);
  await expect(card.getByText("Write access verified", { exact: false })).toHaveCount(0);
  release();
  await expect(card.getByText("Write access verified", { exact: false })).toBeVisible();
});

test("a refused access check is explained and another choice can follow", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  let attempts = 0;
  await page.route(repositoryUrl, (route) => ++attempts === 1
    ? route.fulfill({ status: 403, json: { error: { message: "Refactra is not installed on this repository. Install it on GitHub first." } } })
    : route.fulfill({ json: metadata }));
  await page.goto(authProxy.origin);
  const card = repositoryCard(page);
  await repositoryList(page).getByRole("button", { name: /^fixture\/example/ }).click();
  await expect(card.getByRole("alert")).toHaveText("Refactra is not installed on this repository. Install it on GitHub first.");
  await expect(page.getByRole("region", { name: "Describe the change" })).toHaveCount(0);
  await card.getByRole("button", { name: "Change" }).click();
  await chooseRepository(page);
});

test("access checks can outlast the shared client's seven-second timeout", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.route(repositoryUrl, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 7500));
    await route.fulfill({ json: metadata });
  });
  await page.goto(authProxy.origin);
  await chooseRepository(page);
});

test("sign-out cancels a pending check and a late result does not come back", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  let release!: () => void;
  let delivered!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const lateResponse = new Promise<void>((resolve) => { delivered = resolve; });
  await page.route(repositoryUrl, async (route) => {
    await gate;
    await route.fulfill({ json: metadata });
    delivered();
  });
  await page.goto(authProxy.origin);
  const started = page.waitForRequest((request) => request.url().endsWith("/api/v1/repositories/1001132861"));
  await repositoryList(page).getByRole("button", { name: /^fixture\/example/ }).click();
  await started;
  await expect(repositoryCard(page).getByText("Checking your access", { exact: false })).toBeVisible();
  const cancelled = page.waitForEvent("requestfailed", { predicate: (request) => request.url().endsWith("/api/v1/repositories/1001132861") });
  await signOut(page);
  await cancelled;
  release();
  await lateResponse;
  await expect(page).toHaveURL(`${authProxy.origin}/sign-in`);
  await expect(page.getByText("fixture/example", { exact: true })).toHaveCount(0);
});

test("a repository with too many branches to list takes a typed branch", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.route("**/api/v1/capabilities", (route) => route.fulfill({
    json: { mock_enabled: true, repository_analysis_enabled: true },
  }));
  await page.route(repositoryUrl, (route) => route.fulfill({ json: { ...metadata, branches_truncated: true } }));
  await page.goto(authProxy.origin);
  await chooseRepository(page);
  const branch = page.getByRole("region", { name: "Describe the change" }).getByLabel("Base branch", { exact: true });
  await expect(branch).toHaveJSProperty("tagName", "INPUT");
  await expect(branch).toHaveValue("main");
});

test("the analysis form explains when no analysis worker is running", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.route("**/api/v1/capabilities", (route) => route.fulfill({
    json: { mock_enabled: true, repository_analysis_enabled: true, analysis_worker_available: false },
  }));
  await page.goto(authProxy.origin);
  await chooseRepository(page);
  const analysis = page.getByRole("region", { name: "Describe the change" });
  await expect(analysis.getByText("No analysis worker is running.", { exact: false })).toBeVisible();
  await expect(analysis.getByRole("button", { name: "Generate plan" })).toBeVisible();
});

test("a waitlisted user is sent to the waitlist page instead of repositories", async ({ page, context, authProxy }) => {
  await signIn(context, authProxy.origin);
  await page.route("**/api/v1/auth/session", (route) => route.fulfill({
    json: { authenticated: true, user: { user_id: 777, login: "newcomer" }, access: "waitlisted" },
  }));
  await page.goto(authProxy.origin);
  await expect(page).toHaveURL(`${authProxy.origin}/waitlist`);
  await expect(page.getByRole("heading", { name: "You're on the waitlist" })).toBeVisible();
  await expect(page.getByRole("link", { name: "support@refactra.dev" })).toBeVisible();
  await expect(page.getByRole("list", { name: "Your repositories" })).toHaveCount(0);
  await page.goto(`${authProxy.origin}/history`);
  await expect(page).toHaveURL(`${authProxy.origin}/waitlist`);
  expect(authProxy.calls.some((call) => call.url.startsWith("/api/v1/user/repositories")
    || call.url.startsWith("/api/v1/runs") || call.url === "/api/v1/usage")).toBe(false);
});
