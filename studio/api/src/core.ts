// The Studio never talks to Vinted: every action goes through the Core API.
import type { Config } from "./config.js";

export interface CoreResponse {
  status: number;
  body: unknown;
}

export function coreClient(cfg: Pick<Config, "coreUrl" | "coreToken">, fetchImpl: typeof fetch = fetch) {
  return async function call(method: string, path: string, body?: unknown): Promise<CoreResponse> {
    const res = await fetchImpl(`${cfg.coreUrl}/${path}`, {
      method,
      headers: { Authorization: `Bearer ${cfg.coreToken}`, "Content-Type": "application/json" },
      body: body === undefined || method === "GET" ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30_000),
    });
    const text = await res.text();
    let parsed: unknown = text;
    try {
      parsed = text ? JSON.parse(text) : null;
    } catch {
      /* keep the raw text */
    }
    return { status: res.status, body: parsed };
  };
}
export type CoreCall = ReturnType<typeof coreClient>;
