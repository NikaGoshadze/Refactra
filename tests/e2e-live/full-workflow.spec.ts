import { readFileSync, writeFileSync } from "node:fs";
import { expect, test, type Locator, type Page } from "@playwright/test";

// Live run against the real stack, GitHub and OpenAI. Start it with scripts/run-live-e2e.ps1,
// which prepares the base branch, session, worker and cleanup.
const sessionFile = process.env.REFACTRA_E2E_SESSION_FILE;
const baseBranch = process.env.REFACTRA_E2E_BASE_BRANCH;
const resultFile = process.env.REFACTRA_E2E_RESULT_FILE;
const repositoryName = process.env.REFACTRA_E2E_REPOSITORY;
const repositoryId = Number(process.env.REFACTRA_E2E_REPOSITORY_ID);
const allowWaivers = process.env.REFACTRA_E2E_ALLOW_WAIVERS === "1";
// The README's demo task: small, fully specified and covered by an explicit test file.
const task = process.env.REFACTRA_E2E_TASK || [
  "Extract the `!summary` display logic from `pizza_app/main.py` into a pure `summary_lines` helper",
  "in `pizza_app/chat_summary.py` that returns a list of strings to print. Preserve the exact Georgian",
  "messages, leading newlines, and summary text. Keep command detection and both script and package",
  "startup intact. Treat a missing or empty summary the same way. Add offline tests in",
  "`pizza_app/test_chat_summary.py` for missing, empty, and populated summaries. Use `python.pytest`",
  "on that test file.",
].join(" ");

type Outcome = Record<string, unknown>;

/** Wait until `ready` is visible, failing at once with the text of any visible failure. */
async function waitFor(page: Page, ready: Locator, failures: Locator[], timeout: number) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await ready.isVisible()) return;
    for (const failure of failures) {
      if (await failure.first().isVisible()) {
        throw new Error(`The workflow stopped: ${(await failure.first().innerText()).trim()}`);
      }
    }
    await page.waitForTimeout(5000);
  }
  throw new Error(`Timed out after ${timeout / 60_000} minutes waiting for ${ready}.`);
}

async function connect(page: Page, outcome: Outcome) {
  // The test session skips GitHub's sign-in page, so it holds no GitHub user token and the
  // picker list (GET /user/repositories) cannot be loaded. Supply that list with the subject
  // repository; choosing it still runs the real installation, write-access and branch checks.
  await page.route("**/api/v1/user/repositories", (route) => route.fulfill({
    json: {
      install_url: null, installations: [], truncated: false,
      repositories: [{
        id: repositoryId, full_name: repositoryName, private: false, default_branch: "main",
        installation_id: 0, writable: true,
      }],
    },
  }));
  await page.reload();
  const repository = page.locator("section.repository-card").filter({ has: page.locator("#repository-title") });
  const row = repository.getByRole("list", { name: "Your repositories" })
    .getByRole("button").filter({ hasText: repositoryName! });
  await expect(row).toHaveCount(1, { timeout: 90_000 });
  await row.click();
  await expect(repository.getByText("Write access verified", { exact: false })).toBeVisible({ timeout: 90_000 });
  outcome.repository = (await repository.locator("#repository-title").innerText()).trim();
}

async function analyseAndApprovePlan(page: Page, outcome: Outcome) {
  const analysis = page.getByRole("region", { name: "Describe the change" });
  const branch = analysis.getByLabel("Base branch", { exact: true });
  // A dropdown when the branch list is complete, a text box otherwise.
  if (await branch.evaluate((element) => element.tagName === "SELECT")) await branch.selectOption(baseBranch!);
  else await branch.fill(baseBranch!);
  await analysis.getByLabel("What would you like to refactor?").fill(task);
  const submitted = page.waitForResponse((response) =>
    response.url().endsWith("/api/v1/runs") && response.request().method() === "POST");
  await analysis.getByRole("button", { name: "Generate plan" }).click();
  const response = await submitted;
  const receipt = await response.json();
  expect(response.status(), JSON.stringify(receipt)).toBe(202);
  outcome.runId = receipt.run_id;
  outcome.baseSha = receipt.base_sha;

  const plan = page.getByRole("region", { name: "Plan", exact: true });
  const approve = plan.getByRole("button", { name: /^Approve plan revision \d+$/ });
  await waitFor(page, approve, [analysis.getByText("Analysis failed"), analysis.getByRole("alert")],
    10 * 60_000);
  await expect(approve, "The plan has blockers; see the trace.").toBeEnabled({ timeout: 30_000 });
  await approve.click();
  await expect(plan.getByText(/Revision \d+ approved/)).toBeVisible({ timeout: 60_000 });
}

async function validateAndPublish(page: Page, outcome: Outcome) {
  const result = page.getByRole("region", { name: "Result", exact: true });
  const pullRequest = page.getByRole("region", { name: "Pull request", exact: true });
  const next = result.getByRole("button", { name: "Continue to the pull request" });

  await test.step("candidate generation and validation", async () => {
    await waitFor(page, next, [result.locator(".error-box")], 20 * 60_000);
    const waive = result.getByRole("button", { name: /^Waive check \d+$/ });
    outcome.waivedChecks = await waive.count();
    if (outcome.waivedChecks && !allowWaivers) {
      throw new Error(`${outcome.waivedChecks} required check(s) could not run; rerun with -AllowWaivers to publish anyway.`);
    }
    while (await waive.count()) {
      const name = await waive.first().innerText();
      await result.getByLabel(`Reason to publish without check ${name.replace("Waive check ", "")}`)
        .fill("Live end-to-end test run with -AllowWaivers.");
      await waive.first().click();
      await expect(result.getByRole("button", { name })).toHaveCount(0, { timeout: 60_000 });
    }
  });

  await test.step("publication", async () => {
    await next.click();
    await pullRequest.getByRole("button", { name: "Approve publication" }).click();
    const link = pullRequest.getByRole("link", { name: /^View draft PR #\d+ on GitHub$/ });
    await waitFor(page, link, [pullRequest.locator(".error-box")], 10 * 60_000);
    outcome.pullRequestUrl = await link.getAttribute("href");
  });
}

test("a real task goes from analysis to a draft pull request", async ({ page, context, baseURL }) => {
  test.skip(!sessionFile || !baseBranch || !resultFile || !repositoryName || !(repositoryId > 0),
    "Run through scripts/run-live-e2e.ps1.");
  const outcome: Outcome = { baseBranch, task };
  await context.addCookies([{
    name: "refactra_session", value: readFileSync(sessionFile!, "ascii").trim(),
    url: baseURL!, httpOnly: true, sameSite: "Lax",
  }]);
  try {
    await page.goto("/");
    await test.step("repository access", () => connect(page, outcome));
    await test.step("analysis and plan", () => analyseAndApprovePlan(page, outcome));
    await validateAndPublish(page, outcome);
  } finally {
    // Written even on failure, so the runner can report the run and clean up what was published.
    writeFileSync(resultFile!, JSON.stringify(outcome, null, 2));
  }
});
