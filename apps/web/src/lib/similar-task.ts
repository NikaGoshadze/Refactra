import { request } from "@/lib/api";

const KEY = "refactra-similar-task";

/** A workspace link that preselects a run's repository and branch and fills in its task. The address names only
 * the run: servers refuse an address as long as some tasks. The task itself waits in this tab's storage. */
export function similarTaskLink(run: { run_id: string; repository_id: number; base_branch: string }, task: string) {
  const params = new URLSearchParams({ repository: String(run.repository_id), branch: run.base_branch, run: run.run_id });
  return {
    href: `/?${params}`,
    onNavigate: () => {
      try {
        sessionStorage.setItem(KEY, JSON.stringify([run.run_id, task]));
      } catch { /* Storage can be blocked or full; the workspace then asks the server. */ }
    },
  };
}

/** The task of the run a link names: handed over in this tab, or read from the server, for example in a new tab. */
export async function similarTask(runId: string): Promise<string> {
  try {
    const [id, task] = JSON.parse(sessionStorage.getItem(KEY) ?? "[]");
    sessionStorage.removeItem(KEY); // Used once, so no task outlives a sign-out.
    if (id === runId) return task;
  } catch { /* Blocked or unreadable: ask the server. */ }
  const run = await request<{ task_text: string }>(`runs/${encodeURIComponent(runId)}/timeline`, { signal: AbortSignal.timeout(65000) });
  return run.task_text;
}
