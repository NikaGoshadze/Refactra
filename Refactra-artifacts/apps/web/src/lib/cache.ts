// What this tab already loaded, kept in memory so moving between pages shows it at once while a
// fresh copy loads quietly. It lives only as long as the tab, is never written to storage, is
// keyed by user, and is cleared on sign-out and account deletion.
const store = new Map<string, unknown>();

export function cached<T>(key: string): T | undefined {
  return store.get(key) as T | undefined;
}

export function remember<T>(key: string, value: T): T {
  store.set(key, value);
  return value;
}

export function forgetAll() {
  store.clear();
}
