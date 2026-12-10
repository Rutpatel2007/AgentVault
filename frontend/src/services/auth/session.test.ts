import { describe, expect, it } from "vitest";
import { clearSession, getToken, loadSession, saveSession } from "./session";
import { can } from "./roles";

describe("session storage", () => {
  it("keeps the token in sessionStorage, never localStorage", () => {
    saveSession({ token: "dow_op_x", expiresAt: new Date(Date.now() + 60_000).toISOString(), method: "session" });
    expect(window.sessionStorage.getItem("agentvault.session")).toContain("dow_op_x");
    expect(window.localStorage.length).toBe(0);
    expect(getToken()).toBe("dow_op_x");
    clearSession();
    expect(getToken()).toBeNull();
  });

  it("drops an expired session", () => {
    clearSession();
    window.sessionStorage.setItem(
      "agentvault.session",
      JSON.stringify({ token: "dow_op_old", expiresAt: new Date(Date.now() - 1000).toISOString(), method: "session" }),
    );
    expect(loadSession()).toBeNull();
    expect(window.sessionStorage.getItem("agentvault.session")).toBeNull();
  });
});

describe("roles", () => {
  it("mirrors the backend ranking", () => {
    expect(can("viewer", "viewer")).toBe(true);
    expect(can("viewer", "operator")).toBe(false);
    expect(can("operator", "operator")).toBe(true);
    expect(can("admin", "operator")).toBe(true);
    expect(can("mfa_setup", "viewer")).toBe(false);
    expect(can(null, "viewer")).toBe(false);
  });
});
