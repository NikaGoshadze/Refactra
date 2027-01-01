import { CheckIcon } from "@primer/octicons-react";

const STEPS = ["Repository", "Task", "Plan", "Draft PR"];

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
