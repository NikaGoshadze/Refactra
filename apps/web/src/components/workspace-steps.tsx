import { CheckIcon } from "@primer/octicons-react";
import type { Stage } from "@/components/run-history";

const STEPS = ["Repository", "Task", "Plan", "Draft PR"];

const PLAN = 2;
const DRAFT_PR = 3;
/** The step a run has reached; a draft PR completes them all. A failed run stays where it stopped. */
export const RUN_STEP: Record<Stage, number | null> = {
  analyzing: PLAN, plan_ready: PLAN,
  generating: DRAFT_PR, ready_to_publish: DRAFT_PR, publishing: DRAFT_PR,
  published: STEPS.length, failed: null,
};

/** Where the user is in the workflow; the same four steps as the sign-in page. */
export function WorkspaceSteps({ current }: { current: number }) {
  return (
    <ol className="workspace-steps" aria-label="Progress">
      {STEPS.map((label, index) => {
        const state = index < current ? "done" : index === current ? "current" : "next";
        return <li key={label} className={`step-${state}`} aria-current={state === "current" ? "step" : undefined}>
          <span className="step-marker" aria-hidden="true">
            {state === "done" ? <CheckIcon size={12} /> : index + 1}
          </span>
          <span className="step-label">{label}</span>
        </li>;
      })}
    </ol>
  );
}
