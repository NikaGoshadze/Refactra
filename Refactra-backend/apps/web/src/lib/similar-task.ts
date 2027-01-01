/** A workspace link that preselects a run's repository and branch and fills in its task. */
export function similarTaskHref(run: { repository_id: number; base_branch: string }, task: string) {
  const params = new URLSearchParams({ repository: String(run.repository_id), branch: run.base_branch, task });
  return `/?${params}`;
}
