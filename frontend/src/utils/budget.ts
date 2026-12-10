import type { Budget } from "@/services/api/types";

/** Share of a budget in use: (effective limit − remaining) / effective limit, where the effective limit includes an
 * approved, unexpired extension and remaining already accounts for spent and reserved money. null: no limit. */
export function utilisation(b: Budget | undefined): number | null {
  if (!b || b.limit_usd === null) return null;
  const limit = b.limit_usd + (b.extension_usd ?? 0);
  if (limit <= 0) return 100;
  return ((limit - (b.remaining_usd ?? 0)) / limit) * 100;
}
