// Where the operator's bearer token lives.
//
// The gateway's admin API uses bearer tokens (no cookies), so the browser must hold the token. It is kept in
// sessionStorage, as the existing Security Lab does: it survives a reload but not closing the tab, and it is never
// written to localStorage. A strict script CSP on the console is what protects it from injected scripts.

const KEY = "agentvault.session";

export interface StoredSession {
  token: string;
  /** ISO time the server gave for an operator session; null for the bootstrap token (it does not expire). */
  expiresAt: string | null;
  method: "session" | "bootstrap_token";
  /** From the login response; GET /admin/me does not report it. Not a secret. */
  mfaEnabled?: boolean;
}

// Used only when sessionStorage is unavailable (blocked by the browser); otherwise storage is the single source.
let memory: StoredSession | null = null;

function storage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null; // storage blocked: keep the session in memory for this page only
  }
}

export function loadSession(): StoredSession | null {
  const store = storage();
  if (!store) return memory;
  const raw = store.getItem(KEY);
  if (!raw) return null;
  try {
    const s = JSON.parse(raw) as StoredSession;
    if (typeof s.token !== "string" || !s.token) return null;
    if (s.expiresAt && new Date(s.expiresAt).getTime() <= Date.now()) {
      clearSession();
      return null;
    }
    return s;
  } catch {
    clearSession();
    return null;
  }
}

export function saveSession(s: StoredSession): void {
  const store = storage();
  if (store) store.setItem(KEY, JSON.stringify(s));
  else memory = s;
}

export function clearSession(): void {
  memory = null;
  storage()?.removeItem(KEY);
}

export function getToken(): string | null {
  return loadSession()?.token ?? null;
}

export function updateSession(patch: Partial<StoredSession>): void {
  const s = loadSession();
  if (s) saveSession({ ...s, ...patch });
}
