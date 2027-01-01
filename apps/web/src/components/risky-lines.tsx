"use client";

import { useMemo } from "react";
import { AlertIcon } from "@primer/octicons-react";
import { parseDiff } from "@/components/diff-view";
import { FilePath } from "@/components/rich-text";
import { RISK_LABELS, riskyLines } from "@/lib/risky-lines";

const SHOWN = 12;

/** Existing text the worker found reworded or deleted. `after` is null for deleted text. */
export type TextChange = { path: string; line: number; kind: "text" | "comment"; before: string; after: string | null };

/** The words that differ, so one changed word in a long sentence is easy to see. */
function Changed({ text, other }: { text: string; other: string | null }) {
  if (other === null) return text;
  const words = text.split(" "), others = other.split(" ");
  const shorter = Math.min(words.length, others.length);
  let start = 0, end = 0;
  while (start < shorter && words[start] === others[start]) start++;
  while (end < shorter - start && words.at(-1 - end) === others.at(-1 - end)) end++;
  const changed = words.slice(start, words.length - end).join(" ");
  return <>{words.slice(0, start).map((word) => `${word} `)}{changed && <mark>{changed}</mark>}
    {words.slice(words.length - end).map((word) => ` ${word}`)}</>;
}

function TextChanges({ changes }: { changes: TextChange[] }) {
  return <>
    <p className="plan-muted">
      This change rewords or removes text that was already in your code, such as a message, a prompt or a comment.
      Make sure you wanted that.
    </p>
    <ul className="plan-rows">
      {changes.slice(0, SHOWN).map((item, index) => <li key={index}>
        <div className="plan-row-head">
          <FilePath path={item.path} />
          <span className="plan-muted">{item.after === null ? "was line" : "line"} {item.line}</span>
          <span className="risk-tag">{item.kind === "comment" ? "Comment" : "Text"} {item.after === null ? "deleted" : "reworded"}</span>
        </div>
        <div className="text-change">
          <p><span className="text-change-label">Before</span><del><Changed text={item.before} other={item.after} /></del></p>
          {item.after !== null && <p><span className="text-change-label">After</span><ins><Changed text={item.after} other={item.before} /></ins></p>}
        </div>
      </li>)}
    </ul>
    {changes.length > SHOWN && <p className="plan-muted">…and {changes.length - SHOWN} more in the change below.</p>}
  </>;
}

/** Added lines that reach the network, run commands, read secrets or decode hidden data, and
 * existing text that changed. */
export function RiskyLines({ diff, textChanges = [] }: { diff: string; textChanges?: TextChange[] }) {
  const lines = useMemo(() => riskyLines(parseDiff(diff)), [diff]);
  if (!lines.length && !textChanges.length) return null;
  return (
    <div className="plan-section risky-lines" role="region" aria-labelledby="risky-lines-title">
      <h4 id="risky-lines-title"><AlertIcon size={16} aria-hidden="true" />Read these lines before approving</h4>
      {lines.length > 0 && <><p className="plan-muted">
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
      {lines.length > SHOWN && <p className="plan-muted">…and {lines.length - SHOWN} more in the change below.</p>}</>}
      {textChanges.length > 0 && <TextChanges changes={textChanges} />}
    </div>
  );
}
