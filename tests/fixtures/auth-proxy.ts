import { test as base, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createServer, type IncomingHttpHeaders, type Server } from "node:http";
import path from "node:path";
import { AGREED_COOKIE, PRIVACY_VERSION } from "../../apps/web/src/components/privacy-text";

type Call = { url: string; method: string; headers: IncomingHttpHeaders; body?: string };
/** `capabilities` is what the fixture API reports; null answers 404, like an API that cannot be reached. */
type Proxy = { origin: string; calls: Call[]; capabilities: Record<string, unknown> | null };
export const OAUTH_COOKIE = "refactra_oauth=fixture-attempt; Path=/; HttpOnly; SameSite=Lax";
/** What the browser sends once its user agreed to the current privacy text. */
export const AGREED = { name: AGREED_COOKIE, value: PRIVACY_VERSION };
export const SESSION_COOKIE = "refactra_session=fixture-session; Path=/; HttpOnly; SameSite=Lax";
export const CLEAR_OAUTH = "refactra_oauth=; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; SameSite=Lax";
export const CLEAR_SESSION = "refactra_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax";
export const RUN_ID = "367dfc44-100b-4af2-9ed7-ddf97ae24d52";
export const RUN_PATH = `/api/v1/runs/${RUN_ID}`;
export const PLAN_PATH = `${RUN_PATH}/plan`;
export const PLAN_APPROVAL_PATH = `${PLAN_PATH}/approve`;
export const RESULT_PATH = `${RUN_PATH}/result`;
export const PUBLICATION_APPROVAL_PATH = `${RESULT_PATH}/approve`;
export const WAIVER_PATH = `${RESULT_PATH}/waivers`;
export const REVISED_ARTIFACT = {
  id: "98c1fd19-7102-4250-a458-b9aa083db613", revision: 2, sha256: "c".repeat(64),
};
export const PLAN_PROPOSAL = {
  summary: "<strong>Extract the cart calculation</strong>",
  changes: [{ path: "src/cart.py", action: "MODIFY", intent: "Extract calculation" }],
  acceptance_criteria: [{ id: "AC-1", description: "Preserve totals" }],
  validation_checks: [{ check_id: "VC1", required: true, paths: ["tests/test_cart.py"], criteria_ids: ["AC-1"] }],
  preserve_behavior: ["Return the same total for empty carts."],
  assumptions: ["Keep the public function signature."],
  blocking_questions: ["Which rounding rule should be preserved?"],
};
export const PLAN = {
  artifact: { id: "0dee55db-3437-44ca-bf7b-afa8977a06d3", revision: 1, sha256: "b".repeat(64) },
  approval: null,
  readiness: { blocking_question_count: 1, unsupported_check_ids: ["VC1"], has_required_supported_check: false },
  content: {
    ...PLAN_PROPOSAL, schema_version: "1", run_id: RUN_ID,
    repository: { repository_id: 1001132861, base_branch: "main", base_sha: "a".repeat(40) },
  },
};
export const USER_REPOSITORIES = {
  install_url: "https://github.com/apps/refactra-fixture/installations/new",
  installations: [{
    id: 7, account: "fixture", account_type: "User", repository_selection: "selected",
    settings_url: "https://github.com/settings/installations/7",
  }],
  repositories: [
    { id: 1001132861, full_name: "fixture/example", private: false, default_branch: "main", installation_id: 7, writable: true },
    { id: 1001132862, full_name: "fixture/read-only", private: true, default_branch: "main", installation_id: 7, writable: false },
  ],
  truncated: false,
};
const HISTORY_ITEM = {
  run_id: RUN_ID, repository_id: 1001132861, repository_full_name: "fixture/example", base_branch: "main",
  base_sha: "a".repeat(40), task_summary: "Extract the cart calculation", stage: "published", stop_reason: null,
  plan_revisions: 2, pull_request: { number: 7, url: "https://github.com/fixture/example/pull/7" },
  cost_usd: "0.0421", created_at: "2026-11-20T01:00:00Z", last_activity_at: "2026-11-20T01:30:00Z",
};
export const RUN_HISTORY = {
  runs: [
    HISTORY_ITEM,
    { ...HISTORY_ITEM, run_id: "5d2b5f4e-0c1a-4c55-9a51-2f0e7f1c9a10", repository_full_name: null,
      task_summary: "Rename the order helper", stage: "failed", stop_reason: "Candidate validation failed.",
      plan_revisions: 1, pull_request: null, cost_usd: "0.0100" },
  ],
  next_cursor: null,
};

export const RUN_DETAIL = {
  summary: HISTORY_ITEM,
  task_text: "Extract the cart calculation\ninto a helper.",
  timeline: [{ at: "2026-11-20T01:00:00Z", label: "Run started", link: null }],
  plan_updates: [{ at: "2026-11-20T01:10:00Z", revision: 1, notes: "Leave the file names alone.",
    answers: [{ question: "Which callers matter?", answer: "Only checkout." }] }],
};

/** Choose the fixture repository in the picker and wait for its access check. */
/** The workspace's repository card: a list of repositories, or the chosen one. */
export function repositoryCard(page: import("@playwright/test").Page) {
  return page.locator("section.repository-card").filter({ has: page.locator("#repository-title") });
}

/** Picks a repository from the list and waits for the access check. */
export async function chooseRepository(page: import("@playwright/test").Page, name = "fixture/example") {
  const card = repositoryCard(page);
  await card.getByRole("list", { name: "Your repositories" })
    .getByRole("button", { name: new RegExp(`^${name.replace(/[/.-]/g, "\\$&")}(?![\\w/-])`) }).click();
  await expect(card.getByText("Write access verified", { exact: false })).toBeVisible({ timeout: 12000 });
}

/** Signs out through the avatar menu in the top bar. */
export async function signOut(page: import("@playwright/test").Page) {
  const account = page.getByRole("region", { name: "GitHub account" });
  await account.locator("summary").click();
  await account.getByRole("button", { name: "Sign out", exact: true }).click();
}
export const SAVED_RUN = {
  run_id: RUN_ID, repository_id: 1001132861, base_branch: "main", base_sha: "a".repeat(40),
  status: "NEEDS_HUMAN_REVIEW", analysis_text: "Fixture analysis", stop_reason: null,
};
export const RESULT = {
  id: "0b5bae48-4f12-4ad1-b3f6-1f0640e3d393", run_id: RUN_ID, revision: 1,
  sha256: "d".repeat(64), created_at: "2026-11-20T01:30:00Z", repository: PLAN.content.repository,
  approved_plan: REVISED_ARTIFACT, diff_sha256: "e".repeat(64),
  diff: "--- a/src/cart.py\n+++ b/src/cart.py\n@@ -1 +1 @@\n-return 1\n+return \"<strong>cart</strong>\"\n",
  validation: [{ check_id: "python.pytest", paths: ["tests/test_cart.py"], required: true,
    status: "PASSED", exit_code: 0, output: "3 passed", duration_ms: 50, reason: null, image_id: "fixture" }],
  publication_target: { sha256: "f".repeat(64), commit_sha: "e".repeat(40),
    destination: { ...PLAN.content.repository, head_branch: `refactra/${RUN_ID}/r1` } },
  publication_approval: null,
  publication: null,
};
const PUBLICATION_APPROVAL = {
  result_id: RESULT.id, result_revision: RESULT.revision,
  target_sha256: RESULT.publication_target.sha256, approved_by: 12345,
};

async function listen(server: Server) {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return (server.address() as { port: number }).port;
}

async function close(server: Server) {
  server.closeAllConnections();
  await new Promise<void>((resolve) => server.close(() => resolve()));
}

export const test = base.extend<{}, { authProxy: Proxy }>({
  // Every page these tests open must load without breaking the Content-Security-Policy.
  page: async ({ page }, use) => {
    const violations: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error" && /Content Security Policy/i.test(message.text())) violations.push(message.text());
    });
    await use(page);
    expect(violations, "Content-Security-Policy violations").toEqual([]);
  },
  authProxy: [async ({}, use) => {
    const calls: Call[] = [];
    const proxy: Proxy = { origin: "", calls, capabilities: null };
    let origin = "";
    let publicationApproved = false;
    const api = createServer((request, response) => {
      const call: Call = { url: request.url!, method: request.method!, headers: request.headers };
      calls.push(call);
      const route = request.url!.split("?")[0];
      response.setHeader("Content-Type", "application/json");
      if (route === "/api/v1/auth/github/login") {
        response.writeHead(302, { Location: "https://github.com/login/oauth/authorize?client_id=fixture", "Set-Cookie": OAUTH_COOKIE });
      } else if (route === "/api/v1/auth/github/callback") {
        if (new URL(request.url!, "http://fixture").searchParams.has("error")) {
          response.writeHead(400, { "Set-Cookie": CLEAR_OAUTH }).end(JSON.stringify({ error: { code: "oauth_denied" } }));
          return;
        }
        if (new URL(request.url!, "http://fixture").searchParams.get("code") === "busy") {
          response.writeHead(429, { "Retry-After": "5" }).end(JSON.stringify({ error: { code: "sign_in_busy" } }));
          return;
        }
        response.writeHead(302, { Location: `${origin}/`, "Set-Cookie": [SESSION_COOKIE, CLEAR_OAUTH] });
      } else if (route === "/api/v1/auth/session") {
        const authenticated = request.headers.cookie?.includes("refactra_session=fixture-session") ?? false;
        response.end(JSON.stringify({ authenticated, user: authenticated ? { user_id: 12345, login: "fixture-user" } : null }));
        return;
      } else if (route === "/api/v1/capabilities" && proxy.capabilities) {
        response.end(JSON.stringify(proxy.capabilities));
        return;
      } else if (route === "/api/v1/auth/logout") {
        if (request.headers.origin !== origin || request.headers["x-refactra-csrf"] !== "1") {
          response.writeHead(403).end(JSON.stringify({ error: { code: "csrf_rejected" } }));
          return;
        }
        response.writeHead(204, { "Set-Cookie": [CLEAR_SESSION, CLEAR_OAUTH] });
      } else if (route === "/api/v1/user/repositories") {
        const authenticated = request.headers.cookie?.includes("refactra_session=fixture-session") ?? false;
        response.writeHead(authenticated ? 200 : 401, { "Cache-Control": "public, max-age=3600" });
        response.end(JSON.stringify(authenticated
          ? USER_REPOSITORIES
          : { error: { code: "authentication_required", message: "Sign in to access repositories." } }));
        return;
      } else if (/^\/api\/v1\/repositories\/[1-9][0-9]*$/.test(route)) {
        const id = Number(route.split("/").at(-1));
        if (id === 47) { request.socket.destroy(); return; }
        const authenticated = request.headers.cookie?.includes("refactra_session=fixture-session") ?? false;
        const statuses: Record<number, number> = { 43: 403, 44: 502, 45: 503 };
        const status = !authenticated ? 401 : (statuses[id] ?? 200);
        const codes: Record<number, string> = { 401: "authentication_required", 403: "repository_access_denied", 502: "github_unavailable", 503: "repository_access_unconfigured" };
        const body = status === 200
          ? { repository_id: id, full_name: "fixture/example", default_branch: "main", access: "read-only",
            branches: ["feature/cart", "main"], branches_truncated: false }
          : { error: { code: codes[status], message: "Fixture repository access failed." } };
        response.writeHead(status, {
          "Cache-Control": "public, max-age=3600", "Set-Cookie": "unrelated=must-not-pass; Path=/",
        });
        if (id === 46) setTimeout(() => response.end(JSON.stringify(body)), 5500);
        else response.end(JSON.stringify(body));
        return;
      } else if (route === "/api/v1/usage" && request.method === "GET") {
        const authenticated = request.headers.cookie?.includes("refactra_session=fixture-session") ?? false;
        response.writeHead(authenticated ? 200 : 401, { "Cache-Control": "public, max-age=3600" });
        response.end(JSON.stringify(authenticated
          ? { runs_today: 2, daily_run_limit: 5, month_cost_usd: "0.40", monthly_limit_usd: "3.00",
            day_resets_at: "2026-11-21T00:00:00+00:00", month_resets_at: "2026-12-01T00:00:00+00:00" }
          : { error: { code: "authentication_required", message: "Sign in to access repositories." } }));
        return;
      } else if (route === `${RUN_PATH}/timeline` && request.method === "GET") {
        const authenticated = request.headers.cookie?.includes("refactra_session=fixture-session") ?? false;
        response.writeHead(authenticated ? 200 : 401, { "Cache-Control": "public, max-age=3600" });
        response.end(JSON.stringify(authenticated ? RUN_DETAIL
          : { error: { code: "authentication_required", message: "Sign in to access runs." } }));
        return;
      } else if (route === "/api/v1/history/facets" && request.method === "GET") {
        const authenticated = request.headers.cookie?.includes("refactra_session=fixture-session") ?? false;
        response.writeHead(authenticated ? 200 : 401, { "Cache-Control": "public, max-age=3600" });
        response.end(JSON.stringify(authenticated ? {
          repositories: [
            { repository_id: 1001132861, full_name: "fixture/example", runs: 2 },
            { repository_id: 42, full_name: "fixture/other", runs: 1 },
          ],
          branches: [
            { repository_id: 1001132861, branch: "main", runs: 1 },
            { repository_id: 1001132861, branch: "feature/cart", runs: 1 },
            { repository_id: 42, branch: "develop", runs: 1 },
          ],
        } : { error: { code: "authentication_required" } }));
        return;
      } else if (route === "/api/v1/runs" && request.method === "GET") {
        const authenticated = request.headers.cookie?.includes("refactra_session=fixture-session") ?? false;
        response.writeHead(authenticated ? 200 : 401, { "Cache-Control": "public, max-age=3600" });
        response.end(JSON.stringify(authenticated ? RUN_HISTORY
          : { error: { code: "authentication_required", message: "Sign in to access repositories." } }));
        return;
      } else if (route === "/api/v1/runs") {
        request.setEncoding("utf8");
        call.body = "";
        request.on("data", (chunk) => { call.body += chunk; });
        request.on("end", () => {
          if (request.headers.origin !== origin || request.headers["x-refactra-csrf"] !== "1") {
            response.writeHead(403).end(JSON.stringify({ error: { code: "csrf_rejected" } }));
            return;
          }
          response.writeHead(202, { Location: RUN_PATH, "Cache-Control": "public, max-age=3600" });
          setTimeout(() => response.end(JSON.stringify({ run_id: RUN_ID })), 5500);
        });
        return;
      } else if (([PLAN_PATH, PLAN_APPROVAL_PATH, PUBLICATION_APPROVAL_PATH, WAIVER_PATH].includes(route) && request.method === "POST")
        || (route === RUN_PATH && request.method === "PATCH")) {
        request.setEncoding("utf8");
        call.body = "";
        request.on("data", (chunk) => { call.body += chunk; });
        request.on("end", () => {
          if (request.headers.origin !== origin || request.headers["x-refactra-csrf"] !== "1") {
            response.writeHead(403).end(JSON.stringify({ error: { code: "csrf_rejected" } }));
            return;
          }
          if (!request.headers.cookie?.includes("refactra_session=fixture-session")) {
            response.writeHead(401).end(JSON.stringify({ error: { code: "authentication_required" } }));
            return;
          }
          if (route === RUN_PATH) {
            response.end(JSON.stringify({ title: String(JSON.parse(call.body!).title).trim() }));
            return;
          }
          if (route === WAIVER_PATH) {
            const { result_id, result_sha256, check_index, reason } = JSON.parse(call.body!);
            if (result_id !== RESULT.id || result_sha256 !== RESULT.sha256) {
              response.writeHead(409).end(JSON.stringify({ error: { code: "publication_waiver_conflict" } }));
              return;
            }
            response.end(JSON.stringify({ result_id, result_sha256, check_index,
              check_id: RESULT.validation[check_index].check_id, reason, waived_by: 12345 }));
            return;
          }
          if (route === PUBLICATION_APPROVAL_PATH) {
            const { result_id, target_sha256 } = JSON.parse(call.body!);
            if (result_id !== PUBLICATION_APPROVAL.result_id || target_sha256 !== PUBLICATION_APPROVAL.target_sha256) {
              response.writeHead(409).end(JSON.stringify({ error: { code: "publication_approval_conflict" } }));
              return;
            }
            publicationApproved = true;
            response.end(JSON.stringify(PUBLICATION_APPROVAL));
            return;
          }
          if (route === PLAN_APPROVAL_PATH) {
            const { plan_id, revision, sha256 } = JSON.parse(call.body!);
            if (plan_id !== REVISED_ARTIFACT.id || revision !== REVISED_ARTIFACT.revision || sha256 !== REVISED_ARTIFACT.sha256) {
              response.writeHead(409).end(JSON.stringify({ error: { code: "plan_approval_conflict" } }));
              return;
            }
            response.end(JSON.stringify({ run_id: RUN_ID, approved_by: 12345,
              approved_at: "2026-11-20T01:00:00Z", revision, sha256 }));
            return;
          }
          const { expected_revision, proposal } = JSON.parse(call.body!);
          if (expected_revision !== 1) {
            response.writeHead(409).end(JSON.stringify({ error: { code: "plan_revision_conflict" } }));
            return;
          }
          response.end(JSON.stringify({ content: { ...PLAN.content, ...proposal }, artifact: REVISED_ARTIFACT, approval: null,
            readiness: { blocking_question_count: 0, unsupported_check_ids: [], has_required_supported_check: true } }));
        });
        return;
      } else if (route.startsWith("/api/v1/runs/")) {
        const authenticated = request.headers.cookie?.includes("refactra_session=fixture-session");
        const status = !authenticated ? 401 : [RUN_PATH, PLAN_PATH, RESULT_PATH].includes(route) ? 200 : 404;
        const body = status === 200
          ? request.url!.endsWith("?progress=true") ? { status: "idle", message: null, result: null }
            : route === RESULT_PATH ? { ...RESULT, publication_approval: publicationApproved ? PUBLICATION_APPROVAL : null }
            : route === PLAN_PATH ? PLAN : SAVED_RUN
          : { error: { code: status === 401 ? "authentication_required" : "not_found" } };
        response.writeHead(status, {
          "Cache-Control": "public, max-age=3600", "Set-Cookie": "unrelated=must-not-pass; Path=/",
        }).end(JSON.stringify(body));
        return;
      } else {
        response.writeHead(404);
      }
      response.end();
    });
    const apiPort = await listen(api);
    const probe = createServer();
    const webPort = await listen(probe);
    await close(probe);
    origin = proxy.origin = `http://127.0.0.1:${webPort}`;
    const web = spawn(process.execPath, [require.resolve("next/dist/bin/next"), "start", "--hostname", "127.0.0.1", "--port", String(webPort)], {
      cwd: path.resolve(__dirname, "../../apps/web"), windowsHide: true,
      env: { ...process.env, REFACTRA_API_URL: `http://127.0.0.1:${apiPort}`, NEXT_TELEMETRY_DISABLED: "1",
        REFACTRA_PROXY_BODY_TIMEOUT_MS: "1000" },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let logs = "";
    web.stdout?.on("data", (chunk) => { logs += chunk; });
    web.stderr?.on("data", (chunk) => { logs += chunk; });
    try {
      await expect.poll(async () => {
        try { return (await fetch(origin, { signal: AbortSignal.timeout(1000) })).status; }
        catch { return 0; }
      }, { timeout: 15000, message: "Isolated Next.js server must start after npm run build" }).toBe(200);
      await use(proxy);
    } catch (error) {
      throw new Error(`Auth proxy integration failed. Next.js output:\n${logs}`, { cause: error });
    } finally {
      if (web.exitCode === null && web.signalCode === null) {
        const exited = once(web, "exit");
        web.kill();
        await exited;
      }
      await close(api);
    }
  }, { scope: "worker" }],
});

export { expect };
