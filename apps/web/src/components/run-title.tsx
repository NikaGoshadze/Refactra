"use client";

import { CheckIcon, PencilIcon, XIcon } from "@primer/octicons-react";
import { useState, type FormEvent } from "react";
import { RichText } from "@/components/rich-text";
import { Spinner } from "@/components/working";
import { request } from "@/lib/api";
import { forget } from "@/lib/cache";

/** A run's title with in-place renaming. Without a title yet, the task stands in. */
export function RunTitle({ runId, title, fallback, onRenamed }: {
  runId: string; title: string | null; fallback: string; onRenamed: (title: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(title ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft.trim() || saving) return;
    setSaving(true);
    setError(null);
    try {
      const saved = await request<{ title: string }>(`runs/${runId}`, {
        method: "PATCH", headers: { "X-Refactra-CSRF": "1" }, body: JSON.stringify({ title: draft }),
      });
      onRenamed(saved.title);
      forget("recent:"); // The workspace sidebar would otherwise show the old title first.
      forget("run:"); // So would this page when it is opened again.
      setEditing(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not rename the run.");
    } finally { setSaving(false); }
  }

  if (editing) return <form className="run-title-form" onSubmit={save}>
    <label className="sr-only" htmlFor="run-title-input">Run title</label>
    <input id="run-title-input" value={draft} maxLength={80} autoFocus disabled={saving}
      onChange={(event) => setDraft(event.target.value)}
      onKeyDown={(event) => { if (event.key === "Escape") setEditing(false); }} />
    <button type="submit" className="icon-button" aria-label="Save title" disabled={saving || !draft.trim()}>
      {saving ? <Spinner /> : <CheckIcon size={16} aria-hidden="true" />}
    </button>
    <button type="button" className="icon-button" aria-label="Cancel renaming" disabled={saving}
      onClick={() => { setEditing(false); setDraft(title ?? ""); setError(null); }}>
      <XIcon size={16} aria-hidden="true" />
    </button>
    {error && <p className="error-box" role="alert">{error}</p>}
  </form>;

  return <div className="run-title-row">
    <h2 id="run-title">{title ?? <RichText text={fallback} />}</h2>
    <button type="button" className="icon-button" aria-label="Rename run" title="Rename run"
      onClick={() => { setDraft(title ?? ""); setEditing(true); }}>
      <PencilIcon size={16} aria-hidden="true" />
    </button>
  </div>;
}
