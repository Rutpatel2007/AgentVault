// The one HTTP client for the gateway's admin API. Components never call fetch() directly.
//
// - Same origin by default (the gateway serves the console); VITE_API_BASE overrides it for unusual setups.
// - The operator's bearer token is attached from the session module; it is never logged.
// - Every call has a timeout and honours the caller's AbortSignal (TanStack Query cancels stale requests).
// - Errors become ApiError with the HTTP status and the backend's error code when it gives one.
// - Retries are decided by the query layer (GETs only, never on 4xx), not here.

import { getToken } from "@/services/auth/session";

export const API_BASE: string = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";
export const DEFAULT_TIMEOUT_MS = 15_000;

export class ApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly detail: unknown;

  constructor(status: number, message: string, code: string | null = null, detail: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }

  get isUnauthorized(): boolean {
    return this.status === 401;
  }
  get isForbidden(): boolean {
    return this.status === 403;
  }
  get isNotFound(): boolean {
    return this.status === 404;
  }
  /** No response at all: network down, gateway stopped, or the request timed out. */
  get isNetwork(): boolean {
    return this.status === 0;
  }
}

type Listener = (err: ApiError) => void;
const unauthorizedListeners = new Set<Listener>();

/** Called on any 401 from an authenticated call, so the app can end the session in one place. */
export function onUnauthorized(fn: Listener): () => void {
  unauthorizedListeners.add(fn);
  return () => unauthorizedListeners.delete(fn);
}

/** FastAPI errors: {detail: "text"} | {detail: {code, message}} | {detail: [{loc, msg}]} (validation). */
export function parseErrorBody(status: number, body: unknown, fallback: string): ApiError {
  const detail = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : body;
  if (typeof detail === "string") return new ApiError(status, detail, null, detail);
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const d = detail as { code?: unknown; message?: unknown };
    const message = typeof d.message === "string" ? d.message : fallback;
    return new ApiError(status, message, typeof d.code === "string" ? d.code : null, detail);
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { loc?: unknown[]; msg?: string };
    const field = Array.isArray(first.loc) ? first.loc.filter((p) => p !== "body").join(".") : "";
    return new ApiError(status, field ? `${field}: ${first.msg ?? "invalid"}` : (first.msg ?? fallback), "validation_error", detail);
  }
  return new ApiError(status, fallback, null, body);
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  query?: Record<string, string | number | boolean | null | undefined>;
  signal?: AbortSignal;
  timeoutMs?: number;
  /** Send no Authorization header (login, health). */
  anonymous?: boolean;
  /** Use this token instead of the stored session (checking a token before storing it). */
  token?: string;
  /** Parse the body as a Blob (evidence package downloads). */
  responseType?: "json" | "blob" | "download";
}

export function buildUrl(path: string, query?: RequestOptions["query"]): string {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query ?? {})) {
    if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
  }
  const qs = params.toString();
  return `${API_BASE}${path}${qs ? `?${qs}` : ""}`;
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, query, signal, timeoutMs = DEFAULT_TIMEOUT_MS, anonymous, token, responseType = "json" } = opts;
  const headers: Record<string, string> = { Accept: responseType === "json" ? "application/json" : "*/*" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const bearer = token ?? (anonymous ? null : getToken());
  if (bearer) headers.Authorization = `Bearer ${bearer}`;

  const timeout = AbortSignal.timeout(timeoutMs);
  const combined = signal ? AbortSignal.any([signal, timeout]) : timeout;

  let res: Response;
  try {
    res = await fetch(buildUrl(path, query), {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: combined,
      credentials: "omit",
      cache: "no-store",
    });
  } catch (err) {
    if (signal?.aborted) throw err; // the caller cancelled: let TanStack Query see the AbortError
    const timedOut = timeout.aborted;
    throw new ApiError(0, timedOut ? "The gateway did not answer in time." : "Cannot reach the gateway.", timedOut ? "timeout" : "network");
  }

  if (!res.ok) {
    const parsed: unknown = await res.json().catch(() => null);
    const err = parseErrorBody(res.status, parsed, res.statusText || `HTTP ${res.status}`);
    if (res.status === 401 && bearer && !token) unauthorizedListeners.forEach((fn) => fn(err));
    throw err;
  }
  if (responseType === "blob") return (await res.blob()) as T;
  if (responseType === "download") return { blob: await res.blob(), headers: res.headers } as T;
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  get: <T>(path: string, opts?: Omit<RequestOptions, "method" | "body">) => request<T>(path, { ...opts, method: "GET" }),
  post: <T>(path: string, body?: unknown, opts?: Omit<RequestOptions, "method" | "body">) => request<T>(path, { ...opts, method: "POST", body }),
  put: <T>(path: string, body?: unknown, opts?: Omit<RequestOptions, "method" | "body">) => request<T>(path, { ...opts, method: "PUT", body }),
  patch: <T>(path: string, body?: unknown, opts?: Omit<RequestOptions, "method" | "body">) => request<T>(path, { ...opts, method: "PATCH", body }),
  /** A file download: the body as a Blob plus the response headers (evidence packages carry their manifest hash). */
  download: (path: string, opts?: Omit<RequestOptions, "method" | "body" | "responseType">) =>
    request<{ blob: Blob; headers: Headers }>(path, { timeoutMs: 120_000, ...opts, method: "GET", responseType: "download" }),
  delete: <T>(path: string, opts?: Omit<RequestOptions, "method" | "body">) => request<T>(path, { ...opts, method: "DELETE" }),
};
