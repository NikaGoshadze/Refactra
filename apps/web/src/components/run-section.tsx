"use client";

import { useEffect, useEffectEvent, useRef, useState, type ReactNode } from "react";
import type { Detail } from "@/components/run-detail";
import { AlertIcon, CheckCircleFillIcon, ChevronDownIcon, DotIcon } from "@primer/octicons-react";
import { Spinner } from "@/components/working";
import { runChanges } from "@/lib/api";

/** "off" has nothing to open yet, "turn" waits for the owner, "warn" needs their attention. */
export type SectionTone = "off" | "busy" | "turn" | "warn" | "ok";

/** One part of a run, closed to a single line that always says where it stands. */
export function RunSection({ id, title, tone, status, yourTurn = false, open, onToggle, whenClosed, children }: {
  id: string; title: string; tone: SectionTone; status: ReactNode; yourTurn?: boolean;
  open: boolean; onToggle: () => void; whenClosed?: ReactNode; children: ReactNode;
}) {
  const shown = open && tone !== "off";
  // Rendered once it is first opened, then kept, so closing a section does not lose what was typed in it.
  const [opened, setOpened] = useState(shown);
  if (shown && !opened) setOpened(true);
  return (
    <section id={`run-${id}`} className={`run-section${yourTurn ? " run-section-turn" : ""}`} aria-labelledby={`run-${id}-title`}>
      <h3>
        <button type="button" className="section-head" aria-expanded={shown} aria-controls={opened ? `run-${id}-body` : undefined}
          disabled={tone === "off"} onClick={onToggle}>
          <span className={`section-icon section-${tone}`} aria-hidden="true">
            {tone === "busy" ? <Spinner /> : tone === "ok" ? <CheckCircleFillIcon size={16} />
              : tone === "warn" ? <AlertIcon size={16} /> : <DotIcon size={16} />}
          </span>
          <span id={`run-${id}-title`} className="section-title">{title}</span>
          <span className="section-status">{status}</span>
          {yourTurn && <span className="label label-attention">Your turn</span>}
          <ChevronDownIcon size={16} aria-hidden="true" className="section-chevron" />
        </button>
      </h3>
      {!shown && whenClosed && <div className="section-closed">{whenClosed}</div>}
      {opened && <div id={`run-${id}-body`} className="section-body saved-plan" hidden={!shown}>{children}</div>}
    </section>
  );
}

/** Opens a section when `cue` becomes something new, such as a plan to approve. Otherwise it stays as the owner left it. */
export function useSection(cue: string | null) {
  const [open, setOpen] = useState(cue !== null);
  const [last, setLast] = useState(cue);
  if (cue !== last) {
    setLast(cue);
    if (cue) setOpen(true);
  }
  return [open, setOpen] as const;
}

/** Calls `reload` when the run moves on, so a section need not wait for its own next check. */
export function useRunMoved(detail: Detail | null, reload: () => void) {
  const position = detail && !detail.partial ? `${detail.summary.stage} ${detail.summary.plan_revisions}` : null;
  const last = useRef(position);
  const moved = useEffectEvent(reload);
  useEffect(() => {
    if (last.current && position && last.current !== position) moved();
    last.current = position ?? last.current;
  }, [position]);
}

/** The other way round: when a section sees something newer, the run's summary and the lists of runs reload too. */
export function useTellRuns(seen: string | null) {
  const last = useRef(seen);
  useEffect(() => {
    if (last.current && seen && last.current !== seen) runChanges.dispatchEvent(new Event("change"));
    last.current = seen ?? last.current;
  }, [seen]);
}

/** Brings a section to the top of the window, or with "nearest" only into view, and moves the keyboard there. */
export function revealSection(id: string, block: ScrollLogicalPosition = "start") {
  const section = document.getElementById(`run-${id}`);
  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  section?.querySelector("button")?.focus({ preventScroll: true });
  section?.scrollIntoView({ block, behavior: still ? "auto" : "smooth" });
}
