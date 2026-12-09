import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { AppProviders } from "@/app/providers";
import { routes } from "@/app/router";

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <AppProviders>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return router;
}

afterEach(() => vi.unstubAllGlobals());

describe("sign-in", () => {
  it("sends signed-out visitors to the login page", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json(200, {})));
    const router = renderAt("/dashboard");
    expect(await screen.findByRole("heading", { name: "Sign in to AgentVault" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
  });

  it("asks for a code when the gateway says mfa_required, then signs in", async () => {
    const calls: { url: string; body: unknown }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init: RequestInit) => {
        const body = init.body ? JSON.parse(init.body as string) : null;
        calls.push({ url, body });
        if (url === "/admin/login") {
          if (!body.totp) return json(401, { detail: { code: "mfa_required", message: "Enter the 6-digit code" } });
          return json(200, { token: "dow_op_t", session_id: "ses_1", expires_at: new Date(Date.now() + 3600e3).toISOString(), username: "rut", role: "admin", mfa_enabled: true });
        }
        if (url === "/admin/me") return json(200, { name: "rut", role: "admin", auth_method: "session", operator_id: "op_1", project_ids: null });
        if (url.startsWith("/health/ready")) return json(200, { status: "ready", checks: { database: "ok", schema: "ok", reconciler: "ok", provider: "configured" }, environment: "development", execution_mode: "live" });
        if (url.startsWith("/admin/projects")) return json(200, { projects: [] });
        if (url.startsWith("/admin/approvals")) return json(200, { approvals: [] });
        if (url.startsWith("/admin/held-runs")) return json(200, { held_runs: [] });
        return json(404, { detail: "not mocked" });
      }),
    );
    const user = userEvent.setup();
    const router = renderAt("/login");
    await user.type(await screen.findByLabelText("Username"), "rut");
    await user.type(screen.getByLabelText("Password"), "pw");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await user.type(await screen.findByLabelText("Authentication code"), "123456");
    await user.click(screen.getByRole("button", { name: "Verify and sign in" }));
    expect(await screen.findByText("Gateway ready")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/dashboard");
    expect(calls.filter((c) => c.url === "/admin/login").map((c) => (c.body as { totp?: string }).totp)).toEqual([undefined, "123456"]);
    expect(window.sessionStorage.getItem("agentvault.session")).toContain("dow_op_t");
  });

  it("shows a clear message for wrong credentials", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json(401, { detail: { code: "invalid_login", message: "Invalid username or password" } })));
    const user = userEvent.setup();
    renderAt("/login");
    await user.type(await screen.findByLabelText("Username"), "x");
    await user.type(screen.getByLabelText("Password"), "y");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username, password or code.");
    expect(window.sessionStorage.getItem("agentvault.session")).toBeNull();
  });

  it("sends a session that must enrol a second factor to setup only", async () => {
    window.sessionStorage.setItem("agentvault.session", JSON.stringify({ token: "dow_op_s", expiresAt: null, method: "session" }));
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/admin/me" ? json(200, { name: "new", role: "mfa_setup", auth_method: "session", operator_id: "op_2", project_ids: null }) : json(404, {}),
      ),
    );
    const router = renderAt("/dashboard");
    expect(await screen.findByRole("heading", { name: /Set up two-factor sign-in/ })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/setup-2fa");
  });
});
