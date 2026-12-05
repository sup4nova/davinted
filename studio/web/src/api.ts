import { ref } from "vue";

export class ApiError extends Error {}

export async function get<T = any>(path: string): Promise<T> {
  const r = await fetch(`/api/${path}`);
  if (!r.ok) throw new ApiError(`${r.status} ${await r.text()}`);
  return r.json() as Promise<T>;
}

/** Write through the Core (allowlisted proxy). A 422 carries the Core's readable reason. */
export async function core<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(`/api/core/${path}`, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await r.text();
  const data = text ? JSON.parse(text) : {};
  if (!r.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : data.error ?? `erreur ${r.status}`);
  return data as T;
}

/** Queue a job for the worker and wait for its result (the Core never runs Vinted calls in the request). */
export async function runJob(kind: string, params: Record<string, unknown> = {}, timeoutMs = 180_000): Promise<any> {
  const { id } = await core("POST", "jobs", { kind, params });
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    await new Promise((r) => setTimeout(r, 1500));
    const j = await core("GET", `jobs/${id}`);
    if (j.status === "done") return j.result;
    if (j.status === "failed") throw new ApiError(j.result?.error ?? "tâche échouée");
  }
  throw new ApiError("délai dépassé : la tâche continue côté worker");
}

export const toast = ref<{ text: string; bad: boolean } | null>(null);
let timer: ReturnType<typeof setTimeout> | undefined;
export function say(text: string, bad = false): void {
  toast.value = { text, bad };
  clearTimeout(timer);
  timer = setTimeout(() => (toast.value = null), bad ? 8000 : 3500);
}

export async function attempt<T>(fn: () => Promise<T>, ok?: string): Promise<T | undefined> {
  try {
    const out = await fn();
    if (ok) say(ok);
    return out;
  } catch (e) {
    say(e instanceof Error ? e.message : String(e), true);
    return undefined;
  }
}

export const eur = (n: number | string | null | undefined): string =>
  n === null || n === undefined || n === "" || Number.isNaN(Number(n)) ? "—" : `${Number(n).toFixed(2).replace(".", ",")} €`;
export const day = (d: string | null | undefined): string => (d ? new Date(d).toLocaleDateString("fr-FR") : "—");
export const photoUrl = (id: string | null | undefined): string => (id ? `/api/photos/${id}` : "");
