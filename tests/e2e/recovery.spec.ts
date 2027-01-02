import type { Page, Route } from "@playwright/test";
import { PLAN, PLAN_PATH, RESULT, REVISED_ARTIFACT, RUN_DETAIL, RUN_ID, RUN_PATH, chooseRepository, expect, repositoryCard, test } from "../fixtures/auth-proxy";

// What a page does when a check fails, the sign-in ends or the run changed elsewhere: it keeps what is on
// screen and what was typed, tries again by itself, and always offers a way on.

const READY = { ...PLAN, content: { ...PLAN.content, blocking_questions: [] } };
const REVISED = { ...READY, artifact: REVISED_ARTIFACT, content: { ...READY.content, summary: "The second revision" } };
const RECEIPT = { run_id: RUN_ID, base_branch: "main", base_sha: "a".repeat(40) };
const SECOND_RUN = RUN_ID.replace("367", "467");
const RUNS = "**/api/v1/runs/*";
const SIGNED_OUT = { status: 401, json: { error: { code: "authentication_required", message: "Sign in to access runs." } } };
const HICCUP = { status: 502, json: { error: { code: "github_unavailable", message: "Repository access could not be verified." } } };

type Reply = { status?: number; json?: unknown };
/** The run as the server has it; a test changes it as the run moves on. */
type Server = {
  summary: object; plan: Reply; result: object; approve: Reply; feedback: Reply; publish: Reply; signedOut: boolean;
};

/** Answers the page's requests about a run from `server`, and lists what was asked for. */
async function serve(page: Page, changes: Partial<Server> = {}) {
  const server: Server = {
    summary: { stage: "plan_ready", plan_revisions: 1, pull_request: null }, plan: { json: READY },
    result: { status: "idle", message: null, result: null }, approve: { json: { revision: 1 } },
    feedback: { json: { ...READY, feedback_status: "pending" } }, publish: { json: { result_revision: 1 } },
    signedOut: false, ...changes,
  };
  const asked: string[] = [];
  const answer = (name: string, reply: (runId: string) => Reply) => async (route: Route) => {
    asked.push(`${route.request().method()} ${name}`);
    await route.fulfill(server.signedOut ? SIGNED_OUT : reply(route.request().url().split("/runs/")[1].split("/")[0]));
  };
  await page.route("**/api/v1/capabilities", (route) => route.fulfill({ json: { repository_analysis_enabled: true } }));
  await page.route("**/api/v1/auth/session", (route) => route.fulfill({ json: server.signedOut
    ? { authenticated: false, user: null } : { authenticated: true, user: { user_id: 12345, login: "fixture-user" } } }));
  await page.route(`${RUNS}/timeline`, answer("timeline", (run_id) => ({
    json: { ...RUN_DETAIL, plan_updates: [], summary: { ...RUN_DETAIL.summary, run_id, ...server.summary } } })));
  await page.route(`${RUNS}/result?progress=true`, answer("result", () => ({ json: server.result })));
  await page.route(`${RUNS}/plan`, (route) => route.request().method() === "POST"
    ? answer("plan", () => server.feedback)(route) : answer("plan", () => server.plan)(route));
  await page.route(`${RUNS}/plan/approve`, answer("approve", () => server.approve));
  await page.route(`${RUNS}/result/approve`, answer("publish", () => server.publish));
  return { server, asked };
}

const openRun = (page: Page, origin: string) => page.goto(`${origin}/runs/${RUN_ID}`);
const section = (page: Page, name: string) => page.getByRole("region", { name, exact: true });
const head = (page: Page, name: string) => section(page, name).getByRole("button", { name: new RegExp(`^${name}`) });
const typed = (page: Page) => section(page, "Plan").getByLabel("Changes you want");
const task = (page: Page) => page.getByLabel("What would you like to refactor?");
/** The tab is shown again, which checks the run at once. */
const comeBack = (page: Page) => page.evaluate(() => { document.dispatchEvent(new Event("visibilitychange")); });
/** Lets the page's own clock run, with time for each answer to arrive. */
async function pass(page: Page, seconds: number) {
  for (let second = 0; second < seconds; second += 1) {
    await page.clock.runFor(1000);
    await page.waitForTimeout(15);
  }
}
/** Starts a run in the workspace whose analysis is already done, so its plan shows below the form. */
async function startRun(page: Page, origin: string) {
  let started = 0;
  await page.route("**/api/v1/runs", (route) => route.fulfill({ status: 202, json: { ...RECEIPT, run_id: started++ ? SECOND_RUN : RUN_ID } }));
  await page.route(RUNS, (route) => route.fulfill({ json: { ...RECEIPT, status: "NEEDS_HUMAN_REVIEW", stop_reason: null } }));
  await page.goto(origin);
  await chooseRepository(page);
  await task(page).fill("Review cart");
  await page.getByRole("button", { name: "Generate plan" }).click();
}

test.beforeEach(async ({ context, authProxy }) => {
  await context.addCookies([{ name: "refactra_session", value: "fixture-session", url: authProxy.origin, httpOnly: true }]);
});

test("approving waits while typed changes are not sent", async ({ page, authProxy }) => {
  const { server, asked } = await serve(page);
  await openRun(page, authProxy.origin);
  const plan = section(page, "Plan");
  const approve = plan.getByRole("button", { name: "Approve plan revision 1" });
  await typed(page).fill("Do not touch the tax rounding.");
  await approve.click();
  await expect(plan.getByRole("alert")).toContainText("The changes you typed were not sent");
  await expect(typed(page)).toHaveValue("Do not touch the tax rounding.");
  expect(asked).not.toContain("POST approve");

  // Cleared, the plan can be approved as it is. The keyboard is ready for that.
  await plan.getByRole("button", { name: "Clear the changes" }).click();
  await expect(typed(page)).toHaveValue("");
  await expect(plan.getByRole("alert")).toHaveCount(0);
  await expect(approve).toBeFocused();

  // Sent, they lead to a new revision with an empty form.
  await typed(page).fill("Do not touch the tax rounding.");
  await approve.click();
  const sent = page.waitForRequest((request) => request.method() === "POST" && request.url().endsWith(PLAN_PATH));
  await plan.getByRole("button", { name: "Send the changes" }).click();
  expect((await sent).postDataJSON()).toEqual({ expected_revision: 1, notes: "Do not touch the tax rounding.", answers: [] });
  await expect(head(page, "Plan")).toContainText("Updating the plan");
  server.plan = { json: REVISED };
  await expect(plan.getByText("The second revision")).toBeVisible({ timeout: 10000 });
  await expect(typed(page)).toHaveValue("");
  await plan.getByRole("button", { name: "Approve plan revision 2" }).click();
  await expect(head(page, "Plan")).toContainText("Revision 2 approved");
  expect(asked.filter((call) => call === "POST approve")).toHaveLength(1);
});

test("a failed plan check keeps the plan and typed text and is tried again", async ({ page, authProxy }) => {
  await page.clock.install();
  const { server, asked } = await serve(page);
  await openRun(page, authProxy.origin);
  const plan = section(page, "Plan");
  await typed(page).fill("A long second round of feedback");
  // The plan changed in another window, and the check that should show it fails.
  server.summary = { ...server.summary, plan_revisions: 2 };
  server.plan = HICCUP;
  await comeBack(page);
  await expect.poll(() => asked.filter((call) => call === "GET plan").length).toBe(2);
  await pass(page, 3);
  await expect(typed(page)).toHaveValue("A long second round of feedback");
  await expect(plan.getByRole("alert")).toHaveCount(0);
  server.plan = { json: REVISED };
  await pass(page, 10);
  await expect(plan.getByText("The second revision")).toBeVisible();
  await expect(typed(page)).toHaveValue("A long second round of feedback");

  // When every retry fails the page says so, and still keeps everything.
  server.summary = { ...server.summary, plan_revisions: 3 };
  server.plan = HICCUP;
  asked.length = 0;
  await comeBack(page);
  await pass(page, 40);
  await expect(plan.getByRole("alert")).toHaveText("Repository access could not be verified.");
  expect(asked.filter((call) => call === "GET plan")).toHaveLength(5);
  await expect(plan.getByText("The second revision")).toBeVisible();
  await expect(typed(page)).toHaveValue("A long second round of feedback");
  server.plan = { json: REVISED };
  await plan.getByRole("button", { name: "Retry plan lookup" }).click();
  await expect(plan.getByRole("alert")).toHaveCount(0);
  await expect(typed(page)).toHaveValue("A long second round of feedback");
});

test("waiting for the first plan neither starts over with each check nor stops after a failed one", async ({ page, authProxy }) => {
  await page.clock.install();
  const pending = { status: 404, json: { error: { code: "plan_pending", message: "Preparing plan." } } };
  const { server, asked } = await serve(page, { summary: { stage: "analyzing", plan_revisions: 0, pull_request: null }, plan: pending });
  await openRun(page, authProxy.origin);
  await expect(head(page, "Plan")).toContainText("Writing the plan…");
  await head(page, "Plan").click();
  await page.evaluate(() => {
    const seen = ((window as unknown as { seen: string[] }).seen = []) as string[];
    new MutationObserver(() => {
      const shown = [...document.querySelectorAll(".section-status, #run-plan .working-clock")].map((item) => item.textContent).join(" | ");
      if (seen.at(-1) !== shown) seen.push(shown);
    }).observe(document.body, { subtree: true, childList: true, characterData: true });
  });
  await pass(page, 12);
  server.plan = HICCUP;
  await pass(page, 12);
  server.plan = pending;
  await pass(page, 20);
  const seen = await page.evaluate(() => (window as unknown as { seen: string[] }).seen);
  expect(seen.filter((shown) => shown.includes("Loading…"))).toEqual([]);
  expect(asked.filter((call) => call === "GET plan").length).toBeGreaterThan(5);
  // One clock, counting up from the start.
  const clock = await page.locator("#run-plan .working-clock").textContent();
  expect(Number(clock!.split(":")[1])).toBeGreaterThan(40);
  server.plan = { json: READY };
  await pass(page, 16);
  await expect(head(page, "Plan")).toContainText("Revision 1 is waiting for your approval");
});

test("a run page whose sign-in ended keeps its text and goes on after signing in again", async ({ page, context, authProxy }) => {
  await page.clock.install();
  const { server, asked } = await serve(page);
  await openRun(page, authProxy.origin);
  await typed(page).fill("Two paragraphs of feedback");
  server.signedOut = true;
  await section(page, "Plan").getByRole("button", { name: "Update plan" }).click();
  await expect(section(page, "Plan").getByRole("alert")).toContainText("Sign in to access runs.");
  await comeBack(page);
  const notice = page.getByRole("alert").filter({ hasText: "Your sign-in has ended" });
  await expect(notice).toBeVisible();
  await expect(typed(page)).toHaveValue("Two paragraphs of feedback");
  await expect(page.locator("#run-title")).toBeVisible();
  const links = page.getByRole("link", { name: "Sign in again" });
  await expect(links).toHaveCount(2); // At the top of the page and beside the action that failed.
  for (const link of await links.all()) {
    await expect(link).toHaveAttribute("href", `/sign-in?next=${encodeURIComponent(`/runs/${RUN_ID}`)}`);
  }
  asked.length = 0;
  await comeBack(page);
  await pass(page, 60);
  expect(asked).toEqual([]);

  // The link signs in beside this page and leads back to the run there.
  server.signedOut = false;
  const opened = context.waitForEvent("page");
  await links.first().click();
  await expect(await opened).toHaveURL(`${authProxy.origin}/runs/${RUN_ID}`);
  await comeBack(page);
  await expect(notice).toHaveCount(0);
  await expect(typed(page)).toHaveValue("Two paragraphs of feedback");
  await expect.poll(() => asked).toContain("GET timeline");
});

test("the workspace stops asking once the sign-in ended", async ({ page, authProxy }) => {
  await page.clock.install();
  const { server, asked } = await serve(page, { summary: { stage: "generating", plan_revisions: 1, pull_request: null },
    plan: { json: { ...READY, approval: { revision: 1 } } }, result: { status: "generating", message: null, result: null } });
  await startRun(page, authProxy.origin);
  await expect(head(page, "Result")).toContainText("Generating the change…");
  let lists = 0;
  await page.route("**/api/v1/runs?*", (route) => { lists += 1; return route.fulfill(server.signedOut ? SIGNED_OUT : { json: { runs: [], next_cursor: null } }); });
  server.signedOut = true;
  await pass(page, 20);
  await expect(page.getByRole("alert").filter({ hasText: "Your sign-in has ended" })).toBeVisible();
  await expect(task(page)).toHaveValue("Review cart");
  asked.length = lists = 0;
  await pass(page, 120);
  expect(asked).toEqual([]);
  expect(lists).toBe(0);
  server.signedOut = false;
  server.result = { status: "validating", message: null, result: null };
  await comeBack(page);
  await expect(head(page, "Result")).toContainText("Running the checks…");
});

test("a run whose status cannot be checked is followed again and not offered twice", async ({ page, authProxy }) => {
  await page.clock.install();
  let submitted = 0;
  let status: "fail" | "ANALYZING" = "fail";
  let reads = 0;
  await serve(page);
  await page.route("**/api/v1/runs", (route) => { submitted += 1; return route.fulfill({ status: 202, json: RECEIPT }); });
  await page.route(`**${RUN_PATH}`, (route) => { reads += 1; return status === "fail" ? route.abort("connectionfailed")
    : route.fulfill({ json: { ...RECEIPT, status, stop_reason: null } }); });
  await page.goto(authProxy.origin);
  await chooseRepository(page);
  await task(page).fill("Review cart");
  const card = page.getByRole("region", { name: "Describe the change" });
  await card.locator("button[type=submit]").click();
  await expect.poll(() => reads).toBe(1);
  // A single failure is not worth a message, and another run must not start.
  await expect(card.getByRole("button", { name: "Generating plan…" })).toBeDisabled();
  await expect(card.getByRole("alert")).toHaveCount(0);
  status = "ANALYZING";
  await pass(page, 10);
  expect(reads).toBeGreaterThan(1);
  await expect(card.getByText("Preparing your plan")).toBeVisible();

  status = "fail";
  await pass(page, 90);
  await expect(card.getByRole("alert")).toHaveText("Refactra could not be reached. Check your connection and try again.");
  await expect(card.getByRole("button", { name: "Generate plan" })).toBeDisabled();
  status = "ANALYZING";
  await card.getByRole("button", { name: "Retry status" }).click();
  await expect(card.getByText("Preparing your plan")).toBeVisible();
  expect(submitted).toBe(1);
});

for (const status of [429, 502]) {
  test(`a ${status} on the quiet access check keeps the task being typed`, async ({ page, authProxy }) => {
    await serve(page);
    await page.goto(authProxy.origin);
    await chooseRepository(page);
    await repositoryCard(page).getByRole("button", { name: "Change" }).click();
    let answer = () => {};
    await page.route("**/api/v1/repositories/1001132861", async (route) => {
      await new Promise<void>((resolve) => { answer = resolve; });
      await route.fulfill({ status, json: { error: { code: "busy", message: "Try later." } } });
    });
    await chooseRepository(page); // Known from a moment ago, so it opens while the check runs.
    await task(page).fill("A long careful task description");
    const checked = page.waitForResponse("**/api/v1/repositories/1001132861");
    answer();
    await (await checked).finished();
    await page.waitForTimeout(300);
    await expect(task(page)).toHaveValue("A long careful task description");
    await expect(repositoryCard(page).getByRole("alert")).toHaveCount(0);
  });
}

test("a plan that changed elsewhere can be loaded without losing the text", async ({ page, authProxy }) => {
  const { server, asked } = await serve(page, {
    approve: { status: 409, json: { error: { code: "plan_approval_conflict", message: "Plan revision changed. Reload it before approving." } } },
    feedback: { status: 409, json: { error: { code: "plan_revision_conflict", message: "Reload the latest unapproved plan before sending feedback." } } },
  });
  await openRun(page, authProxy.origin);
  const plan = section(page, "Plan");
  const load = plan.getByRole("button", { name: "Load the latest plan" });
  await plan.getByRole("button", { name: "Approve plan revision 1" }).click();
  await expect(plan.getByRole("alert")).toHaveText("Plan revision changed. Reload it before approving.");
  await typed(page).fill("Keep the Python test.");
  await plan.getByRole("button", { name: "Update plan" }).click();
  await expect(plan.getByRole("alert")).toHaveText("Reload the latest unapproved plan before sending feedback.");
  server.plan = { json: REVISED };
  await load.click();
  await expect(plan.getByText("The second revision")).toBeVisible();
  await expect(plan.getByRole("alert")).toHaveCount(0);
  await expect(typed(page)).toHaveValue("Keep the Python test.");
  await expect(head(page, "Plan")).toBeFocused();
  // The card above follows the newer plan.
  await expect.poll(() => asked.filter((call) => call === "GET timeline").length).toBe(2);
});

test("approving counts while the page checks the plan", async ({ page, authProxy }) => {
  const { server, asked } = await serve(page);
  await openRun(page, authProxy.origin);
  const approve = section(page, "Plan").getByRole("button", { name: "Approve plan revision 1" });
  await expect(approve).toBeEnabled();
  let checks = 0;
  await page.route(`**${PLAN_PATH}`, () => { checks += 1; }); // Never answered.
  server.summary = { ...server.summary, plan_revisions: 2 };
  await comeBack(page);
  await expect.poll(() => checks).toBe(1);
  await approve.click();
  await expect(head(page, "Plan")).toContainText("Revision 1 approved");
  expect(asked).toContain("POST approve");
});

test("a queued publication says how many runs are ahead", async ({ page, authProxy }) => {
  const approved = { ...RESULT, publication_approval: { result_revision: 1 } };
  await serve(page, { summary: { stage: "publishing", plan_revisions: 1, pull_request: null }, plan: { json: { ...READY, approval: { revision: 1 } } },
    result: { status: "publishing", message: null, result: approved, runs_ahead: 3 } });
  await openRun(page, authProxy.origin);
  await expect(head(page, "Pull request")).toContainText("3 runs are ahead of yours in the queue.");
  await head(page, "Pull request").click();
  await expect(section(page, "Pull request").locator(".queue-note")).toHaveText("3 runs are ahead of yours in the queue.");
});

test("browser errors are explained in plain words", async ({ page, authProxy }) => {
  await serve(page);
  const answers = [
    (route: Route) => route.abort("internetdisconnected"),
    (route: Route) => route.fulfill({ status: 502, contentType: "text/html", body: "<html><body>Bad Gateway</body></html>" }),
    (route: Route) => route.fulfill({ status: 500, contentType: "text/plain", body: "Internal Server Error" }),
  ];
  let next = 0;
  await page.route("**/api/v1/runs", (route) => answers[next](route));
  await page.goto(authProxy.origin);
  await chooseRepository(page);
  await task(page).fill("Review cart");
  const card = page.getByRole("region", { name: "Describe the change" });
  const unreachable = "Refactra could not be reached. Check your connection and try again.";
  const down = "Refactra's server is not responding right now. Try again in a moment.";
  for (const message of [unreachable, down, down]) {
    await card.getByRole("button", { name: "Generate plan" }).click();
    await expect(card.getByRole("alert")).toHaveText(message);
    next += 1;
  }
  // A request that takes too long.
  await page.route(`**${RUN_PATH}`, (route) => route.request().method() === "PATCH" ? undefined : route.fallback());
  await openRun(page, authProxy.origin);
  await page.getByRole("button", { name: "Rename run" }).click();
  await page.getByLabel("Run title").fill("Review cart");
  await page.getByRole("button", { name: "Save title" }).click();
  await expect(page.locator(".run-title-form").getByRole("alert"))
    .toHaveText("Refactra took too long to answer. Try again in a moment.", { timeout: 10000 });
});

test("a plan that could not be written says why and offers a similar task", async ({ page, authProxy }) => {
  const reason = "The worker could not generate a plan. Start the run again.";
  await serve(page, { summary: { stage: "failed", plan_revisions: 0, pull_request: null, stop_reason: reason },
    plan: { status: 409, json: { error: { code: "plan_generation_failed", message: "The worker could not generate a plan." } } } });
  await startRun(page, authProxy.origin);
  const plan = section(page, "Plan");
  await expect(head(page, "Plan")).toContainText("No plan could be written");
  await expect(plan.getByRole("alert")).toHaveText(reason);
  await expect(plan.getByRole("button", { name: "Retry plan lookup" })).toHaveCount(0);
  // The workspace starts over with that run's task, also when the next run for the same task ends the same way.
  for (let round = 0; round < 2; round += 1) {
    await plan.getByRole("link", { name: "Start a similar task" }).click();
    await expect(plan).toHaveCount(0);
    await expect(task(page)).toHaveValue(RUN_DETAIL.task_text);
    await page.getByRole("button", { name: "Generate plan" }).click();
    await expect(plan.getByRole("alert")).toHaveText(reason);
  }
});

test("a failed availability check can be tried again", async ({ page, authProxy }) => {
  await serve(page);
  let checks = 0;
  await page.route("**/api/v1/capabilities", (route) => ++checks === 1
    ? route.fulfill({ status: 503, json: { error: { message: "Refactra's server is not responding right now. Try again in a moment." } } })
    : route.fallback());
  await page.goto(authProxy.origin);
  await chooseRepository(page);
  const card = page.getByRole("region", { name: "Describe the change" });
  await expect(card.getByRole("alert")).toHaveText("Refactra's server is not responding right now. Try again in a moment.");
  await card.getByRole("button", { name: "Retry" }).click();
  await expect(task(page)).toBeVisible();
  await expect(card.getByRole("alert")).toHaveCount(0);
});

test("the run card follows the sections below it", async ({ page, authProxy }) => {
  const { server } = await serve(page);
  await openRun(page, authProxy.origin);
  const card = page.locator("section").filter({ has: page.locator("#run-title") });
  await expect(card.getByText("$0.0421")).toBeVisible();
  await typed(page).fill("Keep it small");
  await section(page, "Plan").getByRole("button", { name: "Update plan" }).click();
  await expect(head(page, "Plan")).toContainText("Updating the plan");
  server.summary = { ...server.summary, plan_revisions: 2, cost_usd: "0.0777" };
  server.plan = { json: REVISED };
  await expect(head(page, "Plan")).toContainText("Revision 2", { timeout: 10000 });
  await expect(card.getByText("$0.0777")).toBeVisible();
  // A change that fails while the card already said "Ready to publish".
  server.summary = { ...server.summary, stage: "ready_to_publish" };
  server.plan = { json: { ...REVISED, approval: { revision: 2 } } };
  server.result = { status: "preparing", message: null, result: null };
  await section(page, "Plan").getByRole("button", { name: "Approve plan revision 2" }).click();
  await expect(card.getByText("Ready to publish")).toBeVisible();
  await expect(head(page, "Result")).toContainText("Preparing the commit for review…", { timeout: 10000 });
  server.summary = { ...server.summary, stage: "failed", stop_reason: "Candidate validation failed." };
  server.result = { status: "failed", message: "The worker could not prepare the reviewed commit.", result: null };
  await expect(head(page, "Result")).toContainText("Stopped before it was ready", { timeout: 15000 });
  await expect(card.getByText("Candidate validation failed.")).toBeVisible();
});

test("a long task reaches the workspace without travelling in the address", async ({ page, context, authProxy }) => {
  const long = "სიტყვა ".repeat(570).trim(); // In an address this is about 30 KB, and the server takes 16.
  await serve(page);
  await page.route(`${RUNS}/timeline`, (route) => route.fulfill({ json: { ...RUN_DETAIL, task_text: long } }));
  const link = page.getByRole("link", { name: "Start a similar task" });
  const address = `${authProxy.origin}/?repository=1001132861&branch=main&run=${RUN_ID}`;
  await openRun(page, authProxy.origin);
  await link.click();
  await expect(task(page)).toHaveValue(long);
  await expect(page).toHaveURL(address);
  // Nothing of it stays in the browser's storage, and opened afresh, as in a new tab, the address still works.
  expect(await page.evaluate(() => JSON.stringify(sessionStorage))).not.toContain("სიტყვა");
  const tab = await context.newPage();
  await serve(tab);
  await tab.route(`${RUNS}/timeline`, (route) => route.fulfill({ json: { ...RUN_DETAIL, task_text: long } }));
  await tab.goto(address);
  await expect(task(tab)).toHaveValue(long);
  await tab.close();
  // So it does in a browser that blocks storage.
  await page.addInitScript(() => Object.defineProperty(window, "sessionStorage", { get() { throw new DOMException("Blocked", "SecurityError"); } }));
  await openRun(page, authProxy.origin);
  await link.click();
  await expect(task(page)).toHaveValue(long);
});

test("the keyboard moves to an updated plan unless the owner went on elsewhere", async ({ page, authProxy }) => {
  const { server } = await serve(page);
  await openRun(page, authProxy.origin);
  await typed(page).fill("Keep it small");
  await section(page, "Plan").getByRole("button", { name: "Update plan" }).press("Enter");
  await expect(head(page, "Plan")).toContainText("Updating the plan");
  server.plan = { json: REVISED };
  await expect(head(page, "Plan")).toContainText("Revision 2", { timeout: 10000 });
  await expect(head(page, "Plan")).toBeFocused();

  // Someone who went on to another part of the page is not pulled away from it.
  await typed(page).fill("Smaller still");
  server.feedback = { json: { ...REVISED, feedback_status: "pending" } };
  server.plan = server.feedback;
  await section(page, "Plan").getByRole("button", { name: "Update plan" }).press("Enter");
  await expect(head(page, "Plan")).toContainText("Updating the plan");
  await page.getByRole("button", { name: "Rename run" }).click();
  await expect(page.getByLabel("Run title")).toBeFocused();
  server.plan = { json: { ...REVISED, artifact: { id: "third", revision: 3, sha256: "9".repeat(64) } } };
  await expect(head(page, "Plan")).toContainText("Revision 3", { timeout: 10000 });
  await expect(page.getByLabel("Run title")).toBeFocused();
});

test("the keyboard stays with the pull request after its approval", async ({ page, authProxy }) => {
  const { server } = await serve(page, { summary: { stage: "ready_to_publish", plan_revisions: 1, pull_request: null },
    plan: { json: { ...READY, approval: { revision: 1 } } }, result: { status: "idle", message: null, result: RESULT } });
  await openRun(page, authProxy.origin);
  await page.getByRole("button", { name: "Continue to the pull request" }).press("Enter");
  server.result = { status: "publishing", message: null, result: { ...RESULT, publication_approval: { result_revision: 1 } } };
  await page.getByRole("button", { name: "Approve publication" }).press("Enter");
  await expect(head(page, "Pull request")).toContainText("Pushing the new branch…");
  await expect(head(page, "Pull request")).toBeFocused();
});

test("a plan names the criteria that no check covers, and why an update failed", async ({ page, authProxy }) => {
  const reason = "This run has no model requests left for another plan update.";
  const content = {
    ...READY.content,
    acceptance_criteria: [{ id: "AC-1", description: "Preserve totals" }, { id: "AC-2", description: "The page looks the same" }],
    validation_checks: [
      { ...READY.content.validation_checks[0], check_id: "python.pytest", criteria_ids: ["AC-1"] },
      { ...READY.content.validation_checks[0], check_id: "repository.patch", criteria_ids: ["AC-1", "AC-2"] },
    ],
  };
  await serve(page, { plan: { json: { ...READY, content, feedback_status: "failed", feedback_error: reason } } });
  await openRun(page, authProxy.origin);
  const plan = section(page, "Plan");
  await expect(plan.getByRole("alert")).toHaveText(reason);
  const note = "No check covers this. Review it yourself";
  await expect(plan.getByText(note)).toHaveCount(1);
  await expect(plan.getByRole("listitem").filter({ hasText: note })).toContainText("The page looks the same");
  await expect(plan.getByText(/^covers/)).toHaveText("covers AC-1");
});
