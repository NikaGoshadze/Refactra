type Capabilities = { mock_enabled?: boolean; run_retention_days?: number };

/** What this deployment accepts, read while a page renders on the server. Null when the API does not answer. */
export async function readCapabilities(): Promise<Capabilities | null> {
  try {
    const response = await fetch(`${process.env.REFACTRA_API_URL ?? "http://127.0.0.1:8000"}/api/v1/capabilities`, {
      cache: "no-store", signal: AbortSignal.timeout(3000),
    });
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}
