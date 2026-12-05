// Pure helpers (tested in test/lib.test.ts).
import path from "node:path";

/** Margin of a sale: what it brought minus what it cost. null when a number is missing. */
export function margin(sold: string | number | null, cost: string | number | null): number | null {
  if (sold === null || cost === null || sold === "" || cost === "") return null;
  const m = Number(sold) - Number(cost);
  return Number.isFinite(m) ? Math.round(m * 100) / 100 : null;
}

/** Share of estimates that were within `tolerance` of reality, for the Sourcing ROI screen. */
export function estimateError(estimated: number | null, real: number | null): number | null {
  if (estimated === null || real === null) return null;
  return Math.round((real - estimated) * 100) / 100;
}

/** Resolve a stored file path inside `root`, or null. Stops path traversal and symlink-free escapes. */
export function safeJoin(root: string, stored: string | null): string | null {
  if (!stored) return null;
  const base = path.resolve(root);
  const full = path.resolve(stored);
  return full === base || full.startsWith(base + path.sep) ? full : null;
}

const ALLOWED_PROXY: { method: string; re: RegExp }[] = [
  { method: "PATCH", re: /^items\/\d+$/ },
  { method: "POST", re: /^items\/\d+\/(approve|withdraw|reject|reprepare)$/ },
  { method: "POST", re: /^jobs$/ },
  { method: "GET", re: /^jobs\/\d+$/ },
  { method: "POST", re: /^sourcing\/parse-url$/ },
  { method: "POST", re: /^monitors$/ },
  { method: "PATCH", re: /^monitors\/\d+$/ },
  { method: "DELETE", re: /^monitors\/\d+$/ },
  { method: "POST", re: /^sellers\/\d+\/(black|white|clear)$/ },
  { method: "POST", re: /^price-watches$/ },
  { method: "DELETE", re: /^price-watches\/\d+$/ },
  { method: "POST", re: /^market\/queries$/ },
  { method: "PATCH", re: /^market\/queries\/\d+$/ },
  { method: "POST", re: /^booster\/actions\/\d+\/(approve|skip)$/ },
  { method: "POST", re: /^experiments$/ },
  { method: "POST", re: /^experiments\/\d+\/(start|stop)$/ },
  { method: "GET", re: /^experiments\/\d+\/result$/ },
  { method: "GET", re: /^lab\/regression$/ },
  { method: "POST", re: /^expenses$/ },
  { method: "GET", re: /^config\/public$/ },
];

/** Only these Core routes are reachable from the browser; everything else answers 404. */
export function proxyAllowed(method: string, corePath: string): boolean {
  return ALLOWED_PROXY.some((r) => r.method === method && r.re.test(corePath));
}

/** Rows of a SQL result as plain objects with numbers where the driver gave numeric strings in `numericKeys`. */
export function numbers<T extends Record<string, unknown>>(rows: T[], numericKeys: string[]): T[] {
  return rows.map((r) => {
    const out: Record<string, unknown> = { ...r };
    for (const k of numericKeys) if (out[k] !== null && out[k] !== undefined) out[k] = Number(out[k]);
    return out as T;
  });
}
