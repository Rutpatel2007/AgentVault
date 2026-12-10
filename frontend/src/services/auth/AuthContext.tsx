import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, api, onUnauthorized } from "@/services/api/client";
import type { LoginResponse, Me } from "@/services/api/types";
import { clearSession, loadSession, saveSession } from "./session";

type Status = "loading" | "signed_out" | "signed_in";

interface AuthState {
  status: Status;
  me: Me | null;
  /** Why the last session ended, when it was not the user's choice (expired, revoked). */
  endedReason: string | null;
  login: (username: string, password: string, totp?: string) => Promise<void>;
  loginWithToken: (token: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshMe: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

const ENDED_KEY = "agentvault.session-ended";

function readEndedReason(): string | null {
  try {
    return window.sessionStorage.getItem(ENDED_KEY);
  } catch {
    return null;
  }
}

function writeEndedReason(reason: string | null): void {
  try {
    if (reason) window.sessionStorage.setItem(ENDED_KEY, reason);
    else window.sessionStorage.removeItem(ENDED_KEY);
  } catch {
    /* ignore */
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<Status>(() => (loadSession() ? "loading" : "signed_out"));
  const [me, setMe] = useState<Me | null>(null);
  // Kept in sessionStorage so the reason is still shown if the page reloads on the way to the login screen.
  const [endedReason, setEndedReasonState] = useState<string | null>(() => readEndedReason());
  const setEndedReason = useCallback((reason: string | null) => {
    writeEndedReason(reason);
    setEndedReasonState(reason);
  }, []);

  const endLocally = useCallback(
    (reason: string | null) => {
      clearSession();
      queryClient.clear();
      setMe(null);
      setEndedReason(reason);
      setStatus("signed_out");
    },
    [queryClient, setEndedReason],
  );

  const refreshMe = useCallback(async () => {
    const who = await api.get<Me>("/admin/me");
    setMe(who);
    setStatus("signed_in");
  }, []);

  // Restore a stored session after a reload: the server decides whether it is still valid.
  useEffect(() => {
    if (status !== "loading") return;
    let cancelled = false;
    api
      .get<Me>("/admin/me")
      .then((who) => {
        if (cancelled) return;
        setMe(who);
        setStatus("signed_in");
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.isNetwork) {
          // Gateway unreachable: keep the token; the shell shows the outage and the next reload retries.
          setStatus("signed_out");
          setEndedReason("Cannot reach the gateway to restore your session. Check that it is running, then reload.");
          return;
        }
        endLocally(err instanceof ApiError && err.isUnauthorized ? "Your session has ended. Sign in again." : null);
      });
    return () => {
      cancelled = true;
    };
  }, [status, endLocally, setEndedReason]);

  // Any 401 on an authenticated call ends the session (expired, revoked, account disabled, role changed to none).
  useEffect(
    () => onUnauthorized(() => endLocally("Your session has ended or was revoked. Sign in again.")),
    [endLocally],
  );

  const login = useCallback(
    async (username: string, password: string, totp?: string) => {
      const res = await api.post<LoginResponse>(
        "/admin/login",
        { username, password, ...(totp ? { totp } : {}) },
        { anonymous: true },
      );
      saveSession({ token: res.token, expiresAt: res.expires_at, method: "session", mfaEnabled: res.mfa_enabled });
      setEndedReason(null);
      await refreshMe();
    },
    [refreshMe, setEndedReason],
  );

  const loginWithToken = useCallback(
    async (token: string) => {
      // Verify before storing: a wrong token must not be kept.
      const who = await api.get<Me>("/admin/me", { token });
      saveSession({ token, expiresAt: null, method: "bootstrap_token" });
      setEndedReason(null);
      setMe(who);
      setStatus("signed_in");
    },
    [setEndedReason],
  );

  const logout = useCallback(async () => {
    const s = loadSession();
    if (s?.method === "session") {
      try {
        await api.post("/admin/logout"); // revokes the token server-side
      } catch {
        // Already invalid or the gateway is down: the token is still forgotten locally.
      }
    }
    endLocally(null);
  }, [endLocally]);

  const value = useMemo<AuthState>(
    () => ({ status, me, endedReason, login, loginWithToken, logout, refreshMe }),
    [status, me, endedReason, login, loginWithToken, logout, refreshMe],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
