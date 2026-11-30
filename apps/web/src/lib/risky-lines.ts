import type { DiffFile } from "@/components/diff-view";

/**
 * Added lines worth a closer look before approval. The change is pushed to the user's own
 * repository, where CI runs it with that repository's secrets, so code that reaches the
 * network, runs commands, reads secrets or unpacks hidden data deserves a second read.
 * A match is a prompt to read, not proof of harm; no match is not proof of safety.
 */
export type RiskReason = "network" | "commands" | "secrets" | "hidden-data";

export const RISK_LABELS: Record<RiskReason, string> = {
  network: "Network access",
  commands: "Runs commands",
  secrets: "Reads environment or secrets",
  "hidden-data": "Decodes hidden data",
};

const PATTERNS: [RiskReason, RegExp][] = [
  ["network", /\b(?:requests|httpx|aiohttp|urllib3?|http\.client|socket|smtplib|ftplib|paramiko|axios|XMLHttpRequest|WebSocket|curl|wget)\b|\bfetch\s*\(|https?:\/\//],
  ["commands", /\b(?:subprocess|child_process|execSync|execFileSync|spawnSync)\b|\bos\.(?:system|popen|exec\w*|spawn\w*)\b|\b(?:eval|exec|spawn|__import__)\s*\(|\bnew\s+Function\s*\(/],
  ["secrets", /\bos\.(?:environ|getenv)\b|\bgetenv\s*\(|\bprocess\.env\b|\b[A-Z][A-Z0-9]*_(?:TOKEN|SECRET|API_KEY|PASSWORD)\b|\.ssh\/|\/etc\/(?:passwd|shadow)/],
  ["hidden-data", /\b(?:b64decode|base64|atob|fromCharCode|marshal\.loads|pickle\.loads?|zlib\.decompress)\b|\bcodecs\.decode\b/],
];

export type RiskyLine = { path: string; line: number; text: string; reasons: RiskReason[] };

export function riskyLines(files: DiffFile[]): RiskyLine[] {
  const found: RiskyLine[] = [];
  for (const file of files) {
    for (const line of file.lines) {
      if (line.kind !== "add" || line.new === undefined) continue;
      const reasons = PATTERNS.filter(([, pattern]) => pattern.test(line.text)).map(([reason]) => reason);
      if (reasons.length) found.push({ path: file.path, line: line.new, text: line.text.trim(), reasons });
    }
  }
  return found;
}
