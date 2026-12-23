"use client";

import { XIcon } from "@primer/octicons-react";
import { useEffect, useRef, useSyncExternalStore, type MouseEvent, type RefObject } from "react";
import { AGREED_COOKIE, DeletionFacts, PRIVACY_VERSION, PrivacyFacts } from "@/components/privacy-text";

const YEAR = 365 * 24 * 60 * 60;
const AGREED = `${AGREED_COOKIE}=${PRIVACY_VERSION}`;
const listeners = new Set<() => void>();

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function setAgreed(agreed: boolean) {
  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `${AGREED}; Path=/; Max-Age=${agreed ? YEAR : 0}; SameSite=Lax${secure}`;
  listeners.forEach((listener) => listener());
}

/** Whether this browser agreed to the current privacy text. `onServer` is what the page's own request said, so a
 * remembered tick is there from the start. */
export function useAgreed(onServer: boolean): boolean {
  return useSyncExternalStore(subscribe, () => document.cookie.split("; ").includes(AGREED), () => onServer);
}

/** The tick box, and the privacy text in a box over the page with the same tick at its end. */
export function PrivacyAgreement({ agreed, asked, box, retentionDays }: {
  agreed: boolean; asked: boolean; box: RefObject<HTMLInputElement | null>; retentionDays: number | null;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const missing = asked && !agreed;

  // A tick made while the page was still loading counts too.
  useEffect(() => { if (box.current?.checked) setAgreed(true); }, [box]);

  function open(event: MouseEvent<HTMLAnchorElement>) {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return; // A new tab or window gets the Privacy page.
    event.preventDefault();
    dialog.current?.showModal();
  }

  return <>
    <div className={`agreement${missing ? " is-missing" : ""}`}>
      <label>
        <input ref={box} type="checkbox" checked={agreed} onChange={(event) => setAgreed(event.target.checked)}
          aria-invalid={missing || undefined} aria-describedby={missing ? "agreement-missing" : undefined} />
        <span>I agree to Refactra’s <a href="/privacy" aria-haspopup="dialog" onClick={open}>privacy and data terms</a></span>
      </label>
      {missing && <p id="agreement-missing" role="alert">Tick this box to sign in.</p>}
    </div>
    {/* A click on the dialog itself, not its contents, is a click on the backdrop. */}
    <dialog ref={dialog} className="privacy-dialog" aria-labelledby="privacy-dialog-title"
      onClick={(event) => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <div className="privacy-dialog-content">
        <header>
          <h2 id="privacy-dialog-title">Privacy and data terms</h2>
          <button type="button" aria-label="Close" onClick={() => dialog.current?.close()}><XIcon size={16} aria-hidden="true" /></button>
        </header>
        <h3>What Refactra stores and shares</h3>
        <PrivacyFacts retentionDays={retentionDays} />
        <h3>If you delete your account</h3>
        <DeletionFacts />
        <div className="privacy-dialog-end">
          <label>
            <input type="checkbox" checked={agreed} onChange={(event) => setAgreed(event.target.checked)} />
            <span>I agree to Refactra’s privacy and data terms</span>
          </label>
          <button type="button" onClick={() => dialog.current?.close()}>Done</button>
        </div>
      </div>
    </dialog>
  </>;
}
