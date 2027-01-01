"use client";

import { AlertFillIcon, CheckCircleFillIcon, CheckIcon, CopyIcon, DotIcon, SparkleFillIcon } from "@primer/octicons-react";
import { useEffect, useState } from "react";

function elapsed(seconds: number) {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

/** Shows that work is in progress: a spinning sparkle, moving dots, a running clock and a moving
 * bar, so a long wait never looks like a frozen screen. */
export function Working({ title, detail }: { title: string; detail?: string }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  return (
    <div className="working">
      <span className="working-icon" aria-hidden="true"><SparkleFillIcon size={16} /></span>
      <div className="working-text">
        <p role="status"><strong>{title}</strong><span className="working-dots" aria-hidden="true" /></p>
        {detail && <p className="working-detail">{detail}</p>}
      </div>
      <span className="working-clock" aria-label={`${seconds} seconds elapsed`}>{elapsed(seconds)}</span>
      <span className="working-bar" aria-hidden="true" />
    </div>
  );
}

/** How many runs the worker takes before this one, when any; null when the wait is not a queue. */
export function queueNote(runsAhead: number | null | undefined) {
  if (!runsAhead || runsAhead < 1) return null;
  return runsAhead === 1 ? "1 run is ahead of yours in the queue." : `${runsAhead} runs are ahead of yours in the queue.`;
}

/** A small spinning ring for buttons that are saving. */
export function Spinner() {
  return <span className="spinner" aria-hidden="true" />;
}

/** The stages of a long job, like a GitHub Actions run: finished steps are ticked with how long
 * they took, the current one spins with a running clock, later ones wait. Times are measured
 * from when this page first saw each stage. */
/** A finished step marked `warn` (for example failed checks that a repair follows) shows an alert. */
export function StageList({ steps, current }: { steps: { key: string; label: string; warn?: boolean }[]; current: string }) {
  const [now, setNow] = useState(() => Date.now());
  const [starts, setStarts] = useState<Record<string, number>>({});
  useEffect(() => {
    const mark = () => {
      const time = Date.now();
      setNow(time);
      setStarts((known) => known[current] ? known : { ...known, [current]: time });
    };
    const first = setTimeout(mark, 0);
    const timer = setInterval(mark, 1000);
    return () => { clearTimeout(first); clearInterval(timer); };
  }, [current]);
  const index = steps.findIndex((step) => step.key === current);
  return (
    <div className="stage-card">
      <p className="sr-only" role="status">{steps[index]?.label}</p>
      <ol className="stage-list">
        {steps.map((step, position) => {
          const state = position < index ? "done" : position === index ? "current" : "next";
          const start = starts[step.key];
          const end = state === "current" ? now : starts[steps[position + 1]?.key];
          const seconds = start && end ? Math.max(0, Math.round((end - start) / 1000)) : null;
          const warned = state === "done" && step.warn;
          return <li key={step.key} className={`stage-${state}${warned ? " stage-warn" : ""}`}>
            <span className="stage-icon" aria-hidden="true">
              {warned ? <AlertFillIcon size={16} /> : state === "done" ? <CheckCircleFillIcon size={16} />
                : state === "current" ? <Spinner /> : <DotIcon size={16} />}
            </span>
            <span className="stage-label">{step.label}</span>
            {state !== "next" && seconds !== null && <span className="stage-time">{elapsed(seconds)}</span>}
          </li>;
        })}
      </ol>
      <span className="working-bar" aria-hidden="true" />
    </div>
  );
}

/** A long identifier shown short, GitHub style, with the full value on hover and a copy button. */
export function IdChip({ label, value, length = 7 }: { label: string; value: string; length?: number }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch { /* Copying is a convenience; the full value is in the tooltip. */ }
  }
  return (
    <span className="id-chip" title={value}>
      <span className="id-label">{label}</span>
      <code>{value.slice(0, length)}</code>
      <button type="button" onClick={() => void copy()} aria-label={`Copy full ${label.toLowerCase()}`}>
        {copied ? <CheckIcon size={12} aria-hidden="true" /> : <CopyIcon size={12} aria-hidden="true" />}
      </button>
    </span>
  );
}
