import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, buildUrl, onUnauthorized, parseErrorBody, request } from "./client";
import { saveSession } from "@/services/auth/session";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

afterEach(() => vi.unstubAllGlobals());

describe("parseErrorBody", () => {
  it("reads FastAPI string, coded and validation errors", () => {
    expect(parseErrorBody(404, { detail: "Project not found" }, "x").message).toBe("Project not found");
    const coded = parseErrorBody(401, { detail: { code: "mfa_required", message: "Enter the code" } }, "x");
    expect(coded.code).toBe("mfa_required");
    expect(coded.message).toBe("Enter the code");
    const v = parseErrorBody(422, { detail: [{ loc: ["body", "task", "description"], msg: "Field required" }] }, "x");
    expect(v.message).toBe("task.description: Field required");
    expect(v.code).toBe("validation_error");
    expect(parseErrorBody(500, null, "Internal").message).toBe("Internal");
  });
});

describe("buildUrl", () => {
  it("drops empty values and encodes the rest", () => {
    expect(buildUrl("/admin/monitor", { project_id: "p 1", agent_id: "", limit: 50, since: undefined })).toBe(
      "/admin/monitor?project_id=p+1&limit=50",
    );
  });
});

describe("request", () => {
  it("sends the stored bearer token and no cookies", async () => {
    saveSession({ token: "dow_op_abc", expiresAt: null, method: "session" });
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, { ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    await request("/admin/me");
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer dow_op_abc");
    expect(init.credentials).toBe("omit");
  });

  it("omits the token on anonymous calls", async () => {
    saveSession({ token: "dow_op_abc", expiresAt: null, method: "session" });
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(200, {}));
    vi.stubGlobal("fetch", fetchMock);
    await request("/admin/login", { method: "POST", body: {}, anonymous: true });
    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("notifies listeners on 401 from an authenticated call", async () => {
    saveSession({ token: "dow_op_abc", expiresAt: null, method: "session" });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(401, { detail: "Invalid, expired or revoked operator session" })));
    const seen: ApiError[] = [];
    const off = onUnauthorized((e) => seen.push(e));
    await expect(request("/admin/me")).rejects.toMatchObject({ status: 401 });
    off();
    expect(seen).toHaveLength(1);
  });

  it("turns a network failure into status 0", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const err = await request("/health").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).isNetwork).toBe(true);
  });
});
