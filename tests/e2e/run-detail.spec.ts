import { PLAN, PLAN_PATH, RESULT, RESULT_PATH, RUN_DETAIL, RUN_HISTORY, RUN_ID, RUN_PATH, repositoryCard, test, expect } from "../fixtures/auth-proxy";

const APPROVED = { ...PLAN, approval: { revision: 1 } };
const DRAFT = { status: "idle", message: null, result: { ...RESULT, publication_approval: { result_revision: 1 },
  publication: { status: "draft_opened", number: 7, url: "https://github.com/fixture/example/pull/7" } } };
const TIMELINE = `**${RUN_PATH}/timeline`;

test.beforeEach(async ({ context, page, authProxy }) => {
  authProxy.calls.length = 0;
  await page.route("**/api/v1/capabilities", (route) => route.fulfill({
    json: { mock_enabled: true, repository_analysis_enabled: true },
  }));
  if (!test.info().title.startsWith("signed-out")) {
    await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: authProxy.origin, httpOnly: true }]);
  }
});

test("signed-out visitors are sent to sign in and nothing is requested", async ({ page, authProxy }) => {
  await page.goto(`${authProxy.origin}/runs/${RUN_ID}`);
  await expect(page).toHaveURL(`${authProxy.origin}/sign-in?next=${encodeURIComponent(`/runs/${RUN_ID}`)}`);
  expect(authProxy.calls.some((call) => call.url.startsWith(RUN_PATH))).toBe(false);
});

test("a run page shows its summary, requested changes and saved plan", async ({ page, authProxy }, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 1000 });
  await page.route(`**${PLAN_PATH}`, (route) => route.fulfill({ json: PLAN }));
  await page.goto(`${authProxy.origin}/history`);
  await page.getByRole("link", { name: "Extract the cart calculation" }).first().click();
  await expect(page).toHaveURL(new RegExp(`/runs/${RUN_ID}$`));
  // Without a title yet, the run card is named after its task.
  const run = page.locator("section").filter({ has: page.locator("#run-title") });
  await expect(run.getByText("fixture/example")).toBeVisible();
  await expect(run.getByText("into a helper.", { exact: false })).toBeVisible();
  await expect(run.getByText("Published")).toBeVisible();
  await expect(run.getByRole("link", { name: "Draft PR #7" })).toHaveAttribute("href", "https://github.com/fixture/example/pull/7");
  const similar = new URL(await run.getByRole("link", { name: "Start a similar task" }).getAttribute("href") ?? "", authProxy.origin);
  expect(Object.fromEntries(similar.searchParams)).toEqual({
    repository: "1001132861", branch: "main", task: RUN_DETAIL.task_text,
  });
  await expect(page.getByRole("region", { name: "Timeline" })).toHaveCount(0);
  // The plan waits for the owner, so it is open. What they asked for stays with it.
  const plan = page.getByRole("region", { name: "Plan", exact: true });
  await expect(plan.getByRole("button", { name: /^Plan/ })).toContainText("you asked for 1 change");
  for (const text of ["The change you asked for", "On revision 1", "Leave the file names alone.", "Which callers matter?", "Only checkout."]) {
    await expect(plan.getByText(text)).toBeVisible();
  }
  // Nothing to open in the later sections yet.
  await expect(page.getByRole("button", { name: "Result Starts after you approve the plan" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Pull request Ready after the result" })).toBeDisabled();
  await page.screenshot({ path: testInfo.outputPath("run-detail-desktop.png"), fullPage: true });
});

test("the summary shows at once and the parts of a run load together", async ({ page, authProxy }) => {
  const asked: string[] = [];
  let answer = () => {};
  const held = new Promise<void>((resolve) => { answer = resolve; });
  for (const [path, json] of [[`${RUN_PATH}/timeline`, RUN_DETAIL], [PLAN_PATH, APPROVED], [`${RESULT_PATH}?progress=true`, DRAFT]] as const) {
    await page.route(`**${path}`, async (route) => {
      asked.push(path);
      await held;
      await route.fulfill({ json });
    });
  }
  await page.goto(`${authProxy.origin}/history`);
  await page.getByRole("link", { name: "Extract the cart calculation" }).first().click();
  await expect(page).toHaveURL(new RegExp(`/runs/${RUN_ID}$`));
  // Known from the list, before any part of the run has answered.
  const run = page.locator("section").filter({ has: page.locator("#run-title") });
  await expect(run.getByText("fixture/example")).toBeVisible();
  await expect(run.getByText("into a helper.", { exact: false })).toHaveCount(0);
  await expect.poll(() => [...asked].sort()).toEqual([`${PLAN_PATH}`, `${RESULT_PATH}?progress=true`, `${RUN_PATH}/timeline`].sort());
  answer();
  await expect(run.getByText("into a helper.", { exact: false })).toBeVisible();
});

test("a finished run opens with closed sections that stay as the owner leaves them", async ({ page, authProxy }, testInfo) => {
  await page.route(`**${PLAN_PATH}`, (route) => route.fulfill({ json: APPROVED }));
  await page.route(`**${RESULT_PATH}?progress=true`, (route) => route.fulfill({ json: DRAFT }));
  await page.goto(`${authProxy.origin}/runs/${RUN_ID}`);
  const head = (name: string) => page.getByRole("button", { name: new RegExp(`^${name}`) });
  await expect(head("Plan")).toContainText("Revision 1 approved");
  await expect(head("Result")).toContainText("the check passed");
  await expect(head("Pull request")).toContainText("Draft PR #7 is open");
  for (const name of ["Plan", "Result", "Pull request"]) await expect(head(name)).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByRole("link", { name: "View draft PR #7 on GitHub" })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("run-closed-desktop.png"), fullPage: true });
  // Opening one leaves the others alone, and an approved plan is no longer "ready for review".
  await head("Plan").press("Enter");
  await head("Result").press("Enter");
  await expect(head("Plan")).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("region", { name: "Plan", exact: true }).getByText("Preserve totals")).toBeVisible();
  await expect(page.getByText("Ready for review")).toHaveCount(0);
  await expect(page.getByText("Result revision 1", { exact: false })).toBeVisible();
  await head("Plan").press("Enter");
  await expect(head("Plan")).toHaveAttribute("aria-expanded", "false");
  await expect(head("Result")).toHaveAttribute("aria-expanded", "true");
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath("run-closed-phone.png"), fullPage: true });
});

test("feedback typed in a section survives closing it", async ({ page, authProxy }) => {
  await page.route(`**${PLAN_PATH}`, (route) => route.fulfill({ json: PLAN }));
  await page.goto(`${authProxy.origin}/runs/${RUN_ID}`);
  const plan = page.getByRole("region", { name: "Plan", exact: true });
  await plan.getByLabel("Changes you want").fill("Keep the Python test.");
  await plan.getByRole("button", { name: /^Plan/ }).click();
  await expect(plan.getByLabel("Changes you want")).toBeHidden();
  await plan.getByRole("button", { name: /^Plan/ }).click();
  await expect(plan.getByLabel("Changes you want")).toHaveValue("Keep the Python test.");
});

test("an analyzing run keeps checking until its plan is ready", async ({ page, authProxy }) => {
  let reads = 0;
  await page.route(TIMELINE, (route) => route.fulfill({ json: {
    ...RUN_DETAIL,
    summary: { ...RUN_DETAIL.summary, ...(++reads === 1
      ? { stage: "analyzing", plan_revisions: 0, pull_request: null }
      : { stage: "plan_ready", plan_revisions: 1, pull_request: null }) },
  } }));
  await page.route(`**${PLAN_PATH}`, (route) => reads < 2
    ? route.fulfill({ status: 404, json: { error: { code: "plan_not_found", message: "Plan revision not found." } } })
    : route.fulfill({ json: PLAN }));
  await page.goto(`${authProxy.origin}/runs/${RUN_ID}`);
  await expect(page.getByText("Analyzing", { exact: true })).toBeVisible();
  const head = page.getByRole("region", { name: "Plan", exact: true }).getByRole("button", { name: /^Plan/ });
  await expect(head).toContainText("Writing the plan…");
  await expect(head).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByText("Plan ready for review", { exact: true })).toBeVisible({ timeout: 10000 });
  // The new plan is the owner's turn, so its section opens by itself.
  await expect(head).toContainText("Revision 1 needs your answer");
  await expect(head).toHaveAttribute("aria-expanded", "true");
});

test("a failed load can be retried and the page stays usable on mobile", async ({ page, authProxy }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let reads = 0;
  await page.route(TIMELINE, (route) => ++reads === 1
    ? route.fulfill({ status: 502, json: { error: { message: "Repository access could not be verified." } } })
    : route.fulfill({ json: { ...RUN_DETAIL, summary: { ...RUN_DETAIL.summary, plan_revisions: 0 } } }));
  await page.goto(`${authProxy.origin}/runs/${RUN_ID}`);
  // Next.js adds an empty route-announcer alert, so match this one by its text.
  await expect(page.getByRole("alert").filter({ hasText: "Repository access" }))
    .toHaveText("Repository access could not be verified.");
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.locator("#run-title")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test("a malformed run address shows the not-found page", async ({ page, authProxy }) => {
  const response = await page.goto(`${authProxy.origin}/runs/not-a-run`);
  expect(response?.status()).toBe(404);
});

test("a similar-task link preselects the repository, branch and task", async ({ page, authProxy }) => {
  const params = new URLSearchParams({ repository: "1001132861", branch: "feature/cart", task: "Extract the helper" });
  await page.goto(`${authProxy.origin}/?${params}`);
  const picker = repositoryCard(page);
  await expect(picker.getByText("Write access verified", { exact: false })).toBeVisible();
  await expect(picker.getByRole("heading", { name: "fixture/example" })).toBeVisible();
  const analysis = page.getByRole("region", { name: "Describe the change" });
  await expect(analysis.getByLabel("Base branch", { exact: true })).toHaveValue("feature/cart");
  await expect(analysis.getByLabel("What would you like to refactor?")).toHaveValue("Extract the helper");
});

test("a similar-task link for an unavailable repository changes nothing", async ({ page, authProxy }) => {
  await page.goto(`${authProxy.origin}/?repository=1001132862&branch=main&task=Hidden`);
  const picker = repositoryCard(page);
  await expect(picker.getByRole("heading", { name: "Choose a repository" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Describe the change" })).toHaveCount(0);
});

test("the proxy forwards timeline reads with only the session cookie", async ({ authProxy, request }) => {
  const response = await request.get(`${authProxy.origin}${RUN_PATH}/timeline`, {
    headers: { Cookie: "refactra_session=fixture-session; analytics=private", Authorization: "Bearer must-not-pass" },
  });
  expect(response.status()).toBe(200);
  expect(response.headers()["cache-control"]).toBe("no-store");
  expect((await response.json()).summary.run_id).toBe(RUN_HISTORY.runs[0].run_id);
  expect(authProxy.calls[0].headers.cookie).toBe("refactra_session=fixture-session");
  expect(authProxy.calls[0].headers.authorization).toBeUndefined();
});

test("a run shows its title and can be renamed in place", async ({ page, authProxy }) => {
  let title = "Extract the cart helper";
  await page.route(`**${RUN_PATH}/timeline`, (route) => route.fulfill({
    json: { ...RUN_DETAIL, summary: { ...RUN_DETAIL.summary, title } },
  }));
  // The rename goes through the real website proxy to the fixture API, not a browser stub.
  await page.goto(`${authProxy.origin}/runs/${RUN_ID}`);
  await expect(page.getByRole("heading", { name: "Extract the cart helper" })).toBeVisible();
  // The task stays visible under the title.
  await expect(page.locator(".run-task")).toContainText("Extract the cart calculation");
  await page.getByRole("button", { name: "Rename run" }).click();
  await page.getByLabel("Run title").fill("  Split the cart total ");
  title = "Split the cart total";
  // A change to the run reloads it, so the new title has to hold after that too.
  const reloaded = page.waitForResponse(`**${RUN_PATH}/timeline`);
  await page.getByRole("button", { name: "Save title" }).click();
  await reloaded;
  await expect(page.getByRole("heading", { name: "Split the cart total" })).toBeVisible();
  await expect(page.getByLabel("Run title")).toHaveCount(0);
  const rename = authProxy.calls.find((call) => call.method === "PATCH");
  expect(rename?.url).toBe(RUN_PATH);
  expect(JSON.parse(rename!.body!)).toEqual({ title: "  Split the cart total " });
});
