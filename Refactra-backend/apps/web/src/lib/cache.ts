// What this tab already loaded, kept in memory so moving between pages shows it at once while a
// fresh copy loads quietly. It lives only as long as the tab, is never written to storage, is
// keyed by user, and is cleared on sign-out and account deletion.
const store = new Map<string, { value: unknown; at: number }>();

/** The remembered value, unless it is older than `maxAgeMs`. */
export function cached<T>(key: string, maxAgeMs = Infinity): T | undefined {
  const entry = store.get(key);
  if (!entry || Date.now() - entry.at > maxAgeMs) return undefined;
  return entry.value as T;
}

export function remember<T>(key: string, value: T): T {
  store.set(key, { value, at: Date.now() });
  return value;
}

/** Drops entries whose key starts with `prefix`, after a change makes them out of date. */
export function forget(prefix: string) {
  for (const key of store.keys()) if (key.startsWith(prefix)) store.delete(key);
}

export function forgetAll() {
  store.clear();
}
