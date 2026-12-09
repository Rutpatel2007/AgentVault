import type { Role } from "@/services/api/types";

// Mirrors backend operators.py: viewer < operator < admin. "mfa_setup" has no rank: it may only enrol a second factor.
const RANK: Record<string, number> = { viewer: 0, operator: 1, admin: 2 };

export function can(role: Role | null | undefined, needed: "viewer" | "operator" | "admin"): boolean {
  if (!role) return false;
  const have = RANK[role];
  return have !== undefined && have >= (RANK[needed] ?? 99);
}

export const ROLE_LABEL: Record<string, string> = {
  viewer: "Viewer",
  operator: "Operator",
  admin: "Admin",
  mfa_setup: "Two-factor setup required",
};
