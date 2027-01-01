"use client";

import { useMemo } from "react";
import { AlertIcon } from "@primer/octicons-react";
import { parseDiff } from "@/components/diff-view";
import { FilePath } from "@/components/rich-text";
import { RISK_LABELS, riskyLines } from "@/lib/risky-lines";

const SHOWN = 12;

/** Added lines that reach the network, run commands, read secrets or decode hidden data. */
export function RiskyLines({ diff }: { diff: string }) {
  const lines = useMemo(() => riskyLines(parseDiff(diff)), [diff]);
  if (!lines.length) return null;
  return (
    <div className="plan-section risky-lines" role="region" aria-labelledby="risky-lines-title">
      <h4 id="risky-lines-title"><AlertIcon size={16} aria-hidden="true" />Read these lines before approving</h4>
      <p className="plan-muted">
        Your repository&apos;s CI runs this change with its secrets once the draft pull request opens. These added
        lines reach the network, run commands, read secrets or decode hidden data. That can be fine; make sure
        each one is what the plan asked for.
      </p>
      <ul className="plan-rows">
        {lines.slice(0, SHOWN).map((item) => <li key={`${item.path}:${item.line}`}>
          <div className="plan-row-head">
            <FilePath path={item.path} /><span className="plan-muted">line {item.line}</span>
            {item.reasons.map((reason) => <span key={reason} className="risk-tag">{RISK_LABELS[reason]}</span>)}
          </div>
          <code className="risky-code">{item.text.length > 160 ? `${item.text.slice(0, 159)}…` : item.text}</code>
        </li>)}
      </ul>
      {lines.length > SHOWN && <p className="plan-muted">…and {lines.length - SHOWN} more in the change below.</p>}
    </div>
  );
}
